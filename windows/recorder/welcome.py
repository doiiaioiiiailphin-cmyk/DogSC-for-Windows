"""Welcome window, introduction timeline and contextual Windows privacy links."""
from __future__ import annotations

from PySide6.QtCore import (
    QElapsedTimer, QEvent, QRectF, Qt, QTimer, QUrl,
)
from PySide6.QtGui import (
    QColor, QDesktopServices, QFont, QLinearGradient, QPainter, QPixmap, QRadialGradient, QScreen, QTransform,
)
from PySide6.QtWidgets import QWidget

import ui_motion
from .paint import font, ink, portrait, rounded_path, signature_image, welcome_portrait
from .widgets import (
    Action, AppearanceToggle, CENTER, Surface, TOOL, WA, WINDOW, key_press, label, layout,
    screen_for, set_name, text_line, divider, LEFT, WindowButton, place_window_buttons,
)


def project_title(path):
    # ProjectStore uses a package URL. The Windows MRU stores its manifest.
    if path.name.lower()=="project.json":
        return path.parent.stem if path.parent.suffix.lower()==".dogscproject" else path.parent.name
    return path.stem


class _OpeningAction(Action):
    """PermissionOnboardingContent.label when isOpeningProject is set."""
    def __init__(self,window,*,primary=False,small=False):
        px = window.px
        super().__init__(window.c,window.t("正在打开项目","Opening project"),kind=(
            "primary" if primary else "quiet" if small else "soft"),name="welcome.opening",
            height=px(30 if small else 44),padding=px(5 if small else 16),
            size=px(12 if small else 14),weight=500 if small else 600,
            isize=px(14 if small else 17),gap=px(5 if small else 9),radius=px(11),focus=False)
        self.timer = QTimer(self,interval=16)
        self.timer.timeout.connect(self.update)
        self.clock = QElapsedTimer()
        self.clock.start()
        if not self.c.reduced:
            self.timer.start()
        if small:
            self.setFixedWidth(self.sizeHint().width()+self.isize+self.gap)

    def draw(self,p):
        from .studio import _activity_arc
        self.draw_background(p)
        color = self.c.inverse if self.kind=="primary" else self.c.focus
        side = self.isize
        image = _activity_arc(color,2 if self.devicePixelRatioF()>1 else 1)
        p.save()
        p.translate(self.padding+side/2,self.height()/2)
        if not self.c.reduced:
            p.rotate((self.clock.elapsed()%850)*360/850)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.drawImage(QRectF(-side/2,-side/2,side,side),image)
        p.restore()
        offset = self.padding+side+self.gap
        p.setPen(QColor(self.c.inverse if self.kind=="primary" else self.c.title))
        p.setFont(self.font())
        p.drawText(QRectF(offset,0,self.width()-offset,self.height()),LEFT,self.text())


class DogPortrait(QWidget):
    def __init__(self, shell, parent):
        super().__init__(parent)
        self.c = shell.theme
        self.setMouseTracking(True)
        self.xshift = self.yshift = self.heat = 0.
        self._goal = (0., 0., 0.)
        self._from = self._goal
        self.tilt = ui_motion.Motion(self,"standard",self._step)

    def mouseMoveEvent(self, ev):
        if not self.c.reduced:
            x, y = ev.position().x(), ev.position().y()
            scale = self.width() / 416
            dx,dy = (x-self.width()/2)/(160*scale), (y-self.height()/2)/(160*scale)
            # DogMark.swift places the 320 pt hover target inside a 416 pt glow.
            self._target((dx,dy,1.) if max(abs(dx),abs(dy))<=1. else (0.,0.,0.))

    def leaveEvent(self, ev):
        self._target((0.,0.,0.))

    def _target(self, goal):
        if goal == self._goal:
            return
        self.tilt.stop()
        self._from = (self.xshift,self.yshift,self.heat)
        self._goal = goal
        if self.c.reduced or not self.isVisible():
            self._step(1.)
        else:
            self.tilt.name = "standard" if goal[2] else "envelope"
            self.tilt.play(start=0.)

    def _step(self, f):
        self.xshift,self.yshift,self.heat = (a+(b-a)*f for a,b in zip(self._from,self._goal))
        self.update()

    def paintEvent(self, evt):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.scale(self.width()/416, self.height()/416)
        if not self.heat and not self.xshift and not self.yshift:
            welcome_portrait(p,0,0,416,self.c.dark)
            p.end()
            return
        glow = QRadialGradient(218-self.xshift*9, 218-self.yshift*9, 206)
        glow.setColorAt(0, ink(self.c.focus, .16 if self.c.dark else .10))
        glow.setColorAt(1, ink(self.c.focus, 0))
        p.fillRect(QRectF(0, 0, 416, 416), glow)
        p.translate(208 + 4*self.xshift, 208 + 4*self.yshift - 4*self.heat)
        tilt = QTransform()
        tilt.rotate(self.xshift * 4.6, Qt.Axis.YAxis,320/.45)
        tilt.rotate(self.yshift * -4.3, Qt.Axis.XAxis,320/.45)
        p.setTransform(tilt, True)
        portrait(p, 0, 0, 320, shadow=.30 if self.c.dark else .13,
                 shine=(self.xshift, self.yshift, self.heat))
        p.end()


class Welcome(Surface):
    dissolve = True
    readable_at_rest = True

    def __init__(self, shell, screen=None, review=False):
        area = (screen or screen_for()).availableGeometry()
        # DogLanding is a 520 pt card. The native full-size content view also
        # includes the 1 pt title-bar separator above that card.
        self.scale = min(1., (area.width()-12)/874, (area.height()-12)/521)
        super().__init__(shell, round(874*self.scale), round(521*self.scale), flags=WINDOW, radius=10,
                         title=shell.t("开始使用 DogSC", "Welcome to DogSC"))
        self.stroke_card = False
        self.setObjectName("recorder.welcome")
        self.setAccessibleIdentifier("cn.laogou.dogsc.permission-onboarding")
        self.body.setAccessibleIdentifier("recorder.permission-gate")
        self.review = review
        self.access = False
        self._privacy_error = ""
        self._recent_menu = None
        self.open_error = None
        self.opening = False
        self._open_job = None
        self.page = None
        self.portrait = DogPortrait(shell, self.body)
        self.portrait.setGeometry(self._rect(24, 48, 416, 416))
        self.window_buttons = [WindowButton(self, "minimize", self.showMinimized),
                               WindowButton(self, "close", self.close)]
        place_window_buttons(self, 7)
        self.top = QWidget(self.body)
        self.top.setGeometry(self._rect(16, 21, 838, 30))
        self.appearance = AppearanceToggle(self.shell,"welcome.theme",self.top,self.scale)
        self.bottom = QWidget(self.body)
        self.bottom.setGeometry(self._rect(26, 471, 822, 30))
        self._build()
        self.center(screen)
        self.setAcceptDrops(True)

    def _rect(self, x, y, w, h):
        return QRectF(x*self.scale, y*self.scale, w*self.scale, h*self.scale).toRect()

    def px(self, value):
        return max(1, round(value * self.scale))

    def _text_action(self, parent, key, name, icon, callback, tip=None):
        unit = self.px
        side = {"replay":16, "privacy":14}.get(key,13)
        padding = 0 if key == "privacy" else unit(9 if key == "replay" else 5)
        action = Action(self.c, name, icon, callback, parent=parent, name="welcome."+key,
                        height=unit(30), kind="quiet", size=unit(11.5 if key=="privacy" else 12),
                        isize=unit(side), gap=unit(6 if key in ("replay","privacy") else 5),
                        trailing="down" if key == "recent" else "", trailing_size=unit(11),
                        leading=True, padding=padding, tip=tip, focus=key!="privacy")
        if key == "privacy":
            action.setAttribute(WA.WA_TransparentForMouseEvents)
        action.setFixedWidth(action.sizeHint().width())
        return action

    def _build(self):
        c, t = self.c, self.t
        from .widgets import clear_layout
        if self.top.layout() is not None:
            self.top.layout().removeWidget(self.appearance)
            clear_layout(self.top.layout())
            clear_layout(self.bottom.layout())
        upper = self.top.layout() or layout(self.top, horizontal=True, spacing=4)
        lower = self.bottom.layout() or layout(self.bottom, horizontal=True, spacing=6)
        shield = self._text_action(self.bottom, "privacy", "", "shield", None)
        shield.setFixedSize(self.px(14), self.px(14))
        lower.addWidget(shield)
        replay = self._text_action(self.top, "replay", t("重播开场", "Replay Intro"), "replay",
                                   lambda: self.shell.replay_intro(self))
        # Align the two text origins even when the welcome card is scaled down.
        text_x = self.bottom.x() + shield.width() + lower.spacing()
        replay.gap = text_x - self.top.x() - replay.padding - replay.isize
        replay.setFixedWidth(replay.sizeHint().width())
        upper.addWidget(replay)
        upper.addStretch()
        upper.addWidget(self.appearance)
        note = text_line(t("仅在启用时请求麦克风和摄像头权限。",
                           "Microphone and camera access is requested only when enabled."),
                         c.secondary, self.px(11), 400, self.px(14))
        if c.language != "en":
            self._fit_type(note, self.px(189))
        lower.addWidget(note)
        lower.addStretch()
        if not self.review and not self.open_error:
            lower.addWidget(self._text_action(self.bottom, "library", t("项目库", "Project Library"),
                                               "line:projects", self.shell.show_library))
        if self.open_error:
            pass
        elif self.review:
            lower.addWidget(self._text_action(self.bottom, "return", t("返回工作区", "Return to workspace"),
                                              "right", self.shell.return_workspace))
        elif self.access:
            lower.addWidget(_OpeningAction(self,small=True) if self.opening else
                            self._text_action(self.bottom, "other", t("打开项目", "Open project"), "folder",
                                              lambda: self.shell.open_choice(None)))
        else:
            lower.addWidget(self._text_action(self.bottom, "camera", t("单独录制摄像头", "Record camera only"),
                                              "line:camera", self.shell.camera_studio))
        if self.page:
            self.page.hide()
            self.page.deleteLater()
        self.page = QWidget(self.body)
        box = layout(self.page)
        if self.open_error:
            self._issue(box)
        elif self.access:
            self._access(box)
        else:
            self._welcome(box)
        box.activate()
        access = self.access and self.open_error is None
        w = round(self.scale * (348 if access else 308))
        h = box.sizeHint().height()
        self.page.setGeometry(round((459 if access else 460)*self.scale),
                              (self.body.height()+self.px(1)-h+1)//2, w, h)
        self.page.show()
        self.body.setAttribute(WA.WA_TransparentForMouseEvents,self.opening)
        if self.opening:
            self.setFocus(Qt.FocusReason.OtherFocusReason)
        self.portrait.update()
        self.update()

    def _large(self, text, icon, fn, name, *, primary=False, detail=""):
        if self.opening and name in ("open","resume"):
            return _OpeningAction(self,primary=primary)
        unit = self.px
        return Action(self.c, text, icon, fn, name="welcome."+name, height=unit(44),
                      kind="primary" if primary else "soft", size=unit(14), weight=600,
                      padding=unit(16), radius=unit(11), detail=detail, leading=True,
                      trailing="" if detail else "right", isize=unit(17), gap=unit(9),
                      detail_size=unit(12), trailing_size=unit(15))

    @staticmethod
    def _fit_type(widget, width):
        text = widget.text()
        face = widget.font()
        delta = width - widget.fontMetrics().horizontalAdvance(text)
        old = face.letterSpacing() if face.letterSpacingType() == QFont.SpacingType.AbsoluteSpacing else 0
        face.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, old + delta / len(text))
        widget.setFont(face)
        widget.setFixedWidth(max(width,widget.fontMetrics().horizontalAdvance(text)))

    def _signature(self, size):
        sign = text_line("", self.c.title, size, 700, self.px(56 if size==48 else 29))
        sign.setAccessibleName("DogSC")
        picture = signature_image(size, self.c.title, self.devicePixelRatioF())
        sign.setPixmap(QPixmap.fromImage(picture))
        sign.setFixedWidth(self.px(picture.deviceIndependentSize().width()))
        sign.setScaledContents(self.scale != 1)
        return sign

    def _welcome(self, box):
        t, c = self.t, self.c
        recent = self.shell.recents()
        box.addWidget(self._signature(48))
        note = (t("重温录制和剪辑的常用操作。", "Review capture and editing controls.") if self.review else
                t("录下屏幕，或继续上次的剪辑。", "Record your screen or resume editing.") if recent else
                t("录下屏幕，或打开已有的项目。", "Record your screen or open a project."))
        box.addSpacing(self.px(9))
        message = text_line(note, c.secondary, self.px(14), 400, self.px(17))
        width = 308 if c.language=="en" else 174 if self.review else 188
        message.setFixedWidth(min(self.px(width),message.sizeHint().width()))
        if message.fontMetrics().horizontalAdvance(note) > message.width():
            self._fit_type(message, message.width())
        box.addWidget(message)
        box.addSpacing(self.px(31))
        box.addWidget(self._large(t("查看录制准备", "Review setup") if self.review else
                                  t("打开录制条", "Open recorder"), "record",
                                  self._privacy if self.review else self.shell.show_bar, "record", primary=True))
        box.addSpacing(self.px(10))
        if self.review:
            box.addWidget(self._large(t("重看使用引导", "Replay tour"), "edit", self.shell.tour, "tour"))
        elif recent:
            resume = self._large(t("继续剪辑", "Resume editing"), "edit",
                                 lambda: self.shell.open_choice(recent[0]), "resume", detail=project_title(recent[0]))
            resume.setToolTip(str(recent[0]))
            box.addWidget(resume)
            box.addSpacing(self.px(8))
            extra = layout(horizontal=True)
            extra.addWidget(self._text_action(self.page, "open", t("打开其他项目…", "Other project…"),
                                              "folder", lambda: self.shell.open_choice(None)))
            extra.addStretch()
            if len(recent) > 1:
                self.recent_button = self._text_action(self.page, "recent", t("最近项目", "Recent"),
                                                      "clock", lambda: self._recent(recent))
                extra.addWidget(self.recent_button)
            box.addLayout(extra)
        else:
            box.addWidget(self._large(t("打开项目", "Open project"), "folder",
                                      lambda: self.shell.open_choice(None), "open", detail="Ctrl+O"))

    def _recent(self, recent):
        from studio.editor_tools import EditorActionMenu
        if self._recent_menu is not None:
            self._recent_menu.close()
            return
        # PermissionOnboardingContent uses EditorActionMenu for ten recent
        # items. File names are verbatim even if they match a localized key.
        items = [(project_title(path),lambda p=path:self.shell.open_choice(p)) for path in recent[:10]]
        content = EditorActionMenu(self.recent_button.accessibleName(),items)
        for row,(name,_),path in zip(content.rows,items,recent):
            row.setText(name)
            row.setAccessibleName(name)
            row.setToolTip(str(path))
        self._recent_menu = content.show_at(self.recent_button)
        self._recent_menu.dismissed.connect(lambda:setattr(self,"_recent_menu",None))

    def _issue(self, box):
        px,c,t = self.px,self.c,self.t
        name,reason = self.open_error
        set_name(self.page, "welcome.open.error")
        box.addWidget(self._signature(25))
        box.addSpacing(px(20))
        box.addWidget(text_line(t("暂时无法打开项目","Couldn't Open Project"),c.title,px(22),600,px(26)))
        box.addSpacing(px(12))
        title = text_line("",c.title,px(14),500,px(17))
        title.setText(title.fontMetrics().elidedText(name,Qt.TextElideMode.ElideMiddle,px(308)))
        title.setToolTip(name)
        box.addWidget(title)
        box.addSpacing(px(5))
        detail = label(reason,c.secondary,px(13),400,True)
        detail.setToolTip(reason)
        detail.setFixedWidth(px(308))
        detail.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse |
                                       Qt.TextInteractionFlag.TextSelectableByKeyboard)
        detail.setFixedHeight(max(px(16),min(px(92),detail.heightForWidth(px(308)))))
        box.addWidget(detail)
        box.addSpacing(px(26))
        box.addWidget(self._large(t("打开其他项目…","Other project…"),"folder",
                                  lambda:self.shell.open_choice(None),"open",primary=True))
        box.addSpacing(px(10))
        box.addWidget(self._text_action(self.page,"back",t("返回","Back"),"left",self.back_from_issue))

    def back_from_issue(self):
        self.open_error = None
        self._build()

    def failed_open(self,path,reason):
        self.opening = False
        self.open_error = (project_title(path),str(reason))
        self._build()

    def run_open(self,load):
        """Use the same cancellable worker as Progress, inside the welcome view."""
        from PySide6.QtCore import QEventLoop
        from studio.jobs import Job
        if self.opening:
            return None
        self.opening = True
        outcome,errors = [],[]
        loop = QEventLoop()
        try:
            self._build()
            job = self._open_job = Job(load,outcome.append,errors.append)
            job.delivered.connect(loop.quit)
            loop.exec()
            if job.cancelled.is_set() or self.shell.home is not self:
                return None
            if errors:
                if isinstance(errors[0],InterruptedError):
                    return None
                raise errors[0]
            return outcome[0] if outcome else None
        finally:
            self._open_job = None
            self.opening = False
            if self.shell.home is self and not self.shell._closed and self.isVisible():
                self._build()

    def _privacy(self):
        self.access = not self.access
        self._build()

    def set_privacy_error(self, message):
        self._privacy_error = message
        if self.access and not self.open_error:
            self._privacy_note.setText(message)

    def _access(self, box):
        t, c = self.t, self.c
        from studio.theme import icon as app_icon
        box.addWidget(self._signature(25))
        box.addSpacing(self.px(15))
        title = text_line(t("录制前的准备", "Before recording"), c.title, self.px(24), 600, self.px(28))
        if c.language != "en":
            self._fit_type(title, self.px(138))
        box.addWidget(title)
        # Windows has camera and microphone privacy pages. The two Mac TCC
        # permissions are not prerequisites for the Windows capture backend.
        box.addSpacing(self.px(5))
        self._privacy_note = label(self._privacy_error, c.secondary, self.px(12.5), 400, wrap=True)
        self._privacy_note.setFixedSize(self.px(348), self.px(38))
        self._privacy_note.setAlignment(LEFT)
        box.addWidget(self._privacy_note)
        for which, icon, name, detail in (
            ("webcam", "lens", t("摄像头", "Camera"), t("录制时拍摄自己","Record yourself")),
            ("microphone", "microphone", t("麦克风", "Microphone"), t("录下你的声音","Record your voice")),
        ):
            if which == "microphone":
                line = layout(margin=(self.px(36),0,0,0))
                line.addWidget(divider(c))
                box.addLayout(line)
            row = QWidget()
            row.setFixedHeight(self.px(63))
            controls = layout(row, horizontal=True, spacing=self.px(12))
            mark = label("", c.body)
            side = self.px(18)
            mark.setPixmap(app_icon(icon,side,c.body).pixmap(side,side))
            mark.setAlignment(CENTER)
            mark.setFixedWidth(self.px(24))
            controls.addWidget(mark)
            text = layout(spacing=self.px(4))
            text.addStretch()
            text.addWidget(text_line(name,c.title,self.px(13),600,self.px(16)))
            text.addWidget(text_line(detail,c.secondary,self.px(12),400,self.px(15)))
            text.addStretch()
            controls.addLayout(text,1)
            open_button = Action(c,t("打开设置","Open Settings"),kind="soft",trailing="external",
                                 height=self.px(30),size=self.px(12),trailing_size=self.px(12),
                                 padding=self.px(10),gap=self.px(3),name="welcome."+which,leading=True,
                                 fn=lambda d=which: self.shell.privacy_settings(d))
            open_button.setFixedWidth(max(self.px(83),open_button.sizeHint().width()))
            controls.addWidget(open_button)
            box.addWidget(row)
        box.addSpacing(self.px(14))
        next_step = self._large(t("重看使用引导", "Replay tour") if self.review else
                                t("打开录制条", "Open recorder"), "",
                                self.shell.tour if self.review else self.shell.show_bar, "record", primary=True)
        next_step.setAccessibleIdentifier("welcome.permissions.next")
        box.addWidget(next_step)
        box.addSpacing(self.px(5))
        box.addWidget(self._text_action(self.page, "back", t("返回", "Back"), "left", self._privacy))

    def refresh(self):
        if self.c.reduced:
            self.portrait._target((0.,0.,0.))
        self.reink()
        self._build()

    def paintEvent(self, ev):
        super().paintEvent(ev)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        area = QRectF(self.body.geometry())
        g = QLinearGradient(area.left(), 0, area.center().x(), 0)
        g.setColorAt(0, QColor(self.c.page))
        g.setColorAt(1, QColor(self.c.tools))
        p.fillPath(rounded_path(area, self.radius), g)
        p.end()

    def mousePressEvent(self, ev):
        self.drag_start(ev)

    def mouseMoveEvent(self, ev):
        self.drag_move(ev)

    def mouseReleaseEvent(self, ev):
        self.drag_end(ev)

    def dragEnterEvent(self, ev):
        if any(url.isLocalFile() for url in ev.mimeData().urls()):
            ev.acceptProposedAction()

    def dropEvent(self, ev):
        from pathlib import Path
        for url in ev.mimeData().urls():
            if url.isLocalFile():
                ev.acceptProposedAction()
                self.shell.open_choice(Path(url.toLocalFile()))
                break

    def keyPressEvent(self, ev):
        key = ev.key()
        plain = ev.modifiers() in (Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.KeypadModifier)
        if self.opening:
            if key == Qt.Key.Key_Escape and self._open_job:
                self._open_job.cancel()
            ev.accept()
        elif self.open_error and key == Qt.Key.Key_Escape:
            self.back_from_issue()
        elif self.open_error and plain and key_press(ev,Qt.Key.Key_Return,Qt.Key.Key_Enter):
            self.shell.open_choice(None)
        elif plain and key_press(ev, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if self.review and not self.access:
                self._privacy()
            elif self.review:
                self.shell.tour()
            else:
                self.shell.show_bar()
        elif key == Qt.Key.Key_Escape and self.access:
            self._privacy()
        elif ev.modifiers() == Qt.KeyboardModifier.ControlModifier and key == Qt.Key.Key_Comma:
            self.shell.show_settings()
        elif ev.modifiers() == Qt.KeyboardModifier.ControlModifier and key == Qt.Key.Key_O:
            self.shell.open_choice(None)
        elif ev.modifiers() == Qt.KeyboardModifier.ControlModifier and key == Qt.Key.Key_0:
            self.shell.show_first_guide()
        else:
            super().keyPressEvent(ev)

    def closeEvent(self, ev):
        ev.ignore()
        if self._open_job:
            self._open_job.cancel()
        if self.review:
            self.shell.return_workspace()
        else:
            self.shell.quit_app()


class Introduction(QWidget):
    """Present FirstLight's original frames on the destination display."""

    def __init__(self, shell, welcome):
        from . import _opening

        super().__init__(None, TOOL | Qt.WindowType.NoDropShadowWindowHint)
        self.shell, self.welcome, self.c = shell, welcome, shell.theme
        self.setAttribute(WA.WA_TranslucentBackground)
        target = screen_for(welcome.card().center())
        self._screen_area = target.geometry()
        if isinstance(target, QScreen):
            self.setScreen(target)
        self.screen_obj = self.screen()
        self._physical_area = self.screen_obj.geometry()
        self._density = self.screen_obj.devicePixelRatio()
        self.setGeometry(self._screen_area)
        set_name(self, "welcome.intro", shell.t("DogSC 开场，点按或按 Esc 跳过", "Click or press Esc to skip"))
        self.setToolTip("")
        self.clock = QElapsedTimer()
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.tick)
        self._media = _opening
        self._stream = self._frame = None
        self._original_mouse = welcome.testAttribute(WA.WA_TransparentForMouseEvents)
        self.seconds = 0.
        self.landed = False
        self.done = False

    def play(self):
        if self.c.reduced:
            self.finish()
            return
        viewport = self._media.Viewport.from_window(self._screen_area, self.welcome)
        self._stream = self._media.Playback(self.c.dark, viewport)
        # Replay keeps the existing card underneath. First launch only brings
        # the card forward at the original 2.51-second handoff.
        self.welcome.portrait.hide()
        self.welcome.setAttribute(WA.WA_TransparentForMouseEvents)
        self.timer.start(1)
        self.show()
        self.raise_()
        self.activateWindow()
        self.shell.exclude(self)

    def tick(self):
        if self.done:
            return
        screen = self.screen()
        if (self.c.reduced or screen is None or screen != self.screen_obj
                or screen.geometry() != self._physical_area or screen.devicePixelRatio() != self._density):
            self.finish()
            return
        if self._stream.error is not None:
            import logging
            logging.getLogger(__name__).warning("Opening playback stopped: %s", self._stream.error)
            self.finish()
            return
        if not self.clock.isValid():
            self._frame = self._stream.advance(0)
            if self._frame is None:
                self.timer.start(2)
                return
            self.clock.start()
            self.update()
        elapsed = self.clock.nsecsElapsed()
        self.seconds = elapsed / 1_000_000_000
        if elapsed >= self._media.DURATION_NS:
            self.finish()
            return
        if elapsed >= self._media.LANDING_NS and not self.landed:
            self.landed = True
            if not self.welcome.isVisible():
                self.welcome.present(False)
                self.raise_()
        rate = self._media.FPS
        index = elapsed * rate // 1_000_000_000
        sample = self._stream.advance(index)
        if sample is not None:
            self._frame = sample
            self.update()
        # Schedule against the same monotonic clock for the entire sequence.
        # A delayed decoder holds the last real frame and catches up directly.
        boundary = min(((index + 1) * 1_000_000_000 + rate - 1) // rate, self._media.DURATION_NS)
        if not self.landed:
            boundary = min(boundary, self._media.LANDING_NS)
        delay = max(1, (boundary - self.clock.nsecsElapsed() + 999_999) // 1_000_000)
        self.timer.start(2 if self._frame.index < index else delay)

    def finish(self, present=True):
        if self.done:
            return
        self.done = True
        self.timer.stop()
        self.welcome.setAttribute(WA.WA_TransparentForMouseEvents, self._original_mouse)
        self.welcome.portrait.show()
        # Once the card has landed it is visible without its portrait. Flush
        # the queued paint before raising it or removing the covering film.
        self.welcome.portrait.repaint()
        if present:
            self.welcome.present(True)
        self.hide()
        self.shell.intro = None
        if self._stream is not None:
            self._stream.close()
        self._frame = self._stream = None
        self.deleteLater()

    def mousePressEvent(self, ev):
        ev.accept()
        if ev.button() == Qt.MouseButton.LeftButton:
            self.finish()

    def keyPressEvent(self, ev):
        if key_press(ev, Qt.Key.Key_Escape, Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.finish()
        else:
            super().keyPressEvent(ev)

    def closeEvent(self, ev):
        ev.ignore()
        self.finish()

    def event(self, ev):
        if ev.type() == QEvent.Type.WindowDeactivate and self.isVisible() and not self.done:
            QTimer.singleShot(0, self._deactivated)
        return super().event(ev)

    def _deactivated(self):
        if not self.done and not self.isActiveWindow() and not self.welcome.isActiveWindow():
            self.finish(False)
            self.welcome.present(False)

    def paintEvent(self, event):
        if self.done or self._stream is None:
            return
        if not self.timer.isActive():
            index = min(self._media.COUNT - 1, max(0, int(self.seconds * self._media.FPS)))
            if self._frame is None or self._frame.index != index:
                self._frame = self._stream.seek(index)
        if self._frame is not None:
            with QPainter(self) as painter:
                self._frame.paint(painter)
