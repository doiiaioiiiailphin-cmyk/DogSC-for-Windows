"""Camera studio's manuscript editor and draggable reading card."""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from math import ceil, floor, isfinite
import re

from PySide6.QtCore import QEvent, QRectF, Qt, QTextBoundaryFinder, QTimer
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPen
from PySide6.QtWidgets import QGraphicsDropShadowEffect, QWidget

import ui_motion
from .geometry import clamp
from .label_metrics import WIDTHS
from .paint import font, ink, rounded_path
from .widgets import Action, LEFT, ScriptEditor, Segments, label, set_name


_PUNCTUATION = re.compile(r'([。！？!?；;\r\n]+|[.]+(?=\s|$)|…+)[”’」』）)"]*|[，：:]|(?<!\d),|,(?!\d)')
_QUANTITY = re.compile(r"[0-9０-９]+(?:[.,][0-9０-９]+)*(?:[ \t]*[十百千万亿萬億]+)?(?:[ \t]*[%％]|[ \t]+[A-Za-z]+)?")


@dataclass(frozen=True)
class Cue:
    offset: int
    text: str


def _boundaries(text, unit, offsets):
    finder = QTextBoundaryFinder(unit, text)
    finder.toStart()
    while (edge := finder.toNextBoundary()) >= 0:
        yield bisect_right(offsets, edge) - 1


def reading_lines(text, width, face):
    """Keep Qt's UTF-16 offsets, including accented text and surrogate pairs."""
    if not text.strip():
        return []
    metrics = QFontMetricsF(face)
    limit = max(1, min(width - 2, face.pixelSize() * 20))
    offsets = [0]
    for ch in text:
        offsets.append(offsets[-1] + 1 + (ord(ch) > 0xffff))
    sentences, clauses = [], []
    for match in _PUNCTUATION.finditer(text):
        (sentences if match[1] else clauses).append(match.end())
    sentences.append(len(text))
    boundaries = QTextBoundaryFinder.BoundaryType
    words = set(_boundaries(text, boundaries.Word, offsets))
    for match in _QUANTITY.finditer(text):
        words.difference_update(range(match.start() + 1, match.end()))
        words.add(match.start())
    words = sorted(words)
    graphemes = list(_boundaries(text, boundaries.Grapheme, offsets))

    cues = []
    pos = 0
    while pos < len(text):
        sentence = sentences[bisect_right(sentences, pos)]
        left = bisect_right(graphemes, pos)
        right = bisect_right(graphemes, sentence) - 1
        # Bound each shaping call, even when the speaker pastes a long paragraph.
        right = min(right, left + max(128, round(limit)))
        while left < right:
            mid = (left + right + 1) // 2
            if metrics.horizontalAdvance(text[pos:graphemes[mid]]) <= limit:
                left = mid
            else:
                right = mid - 1
        end = graphemes[left]
        if end < sentence:
            for choices in (clauses, words):
                idx = bisect_right(choices, end) - 1
                if idx >= 0 and choices[idx] > pos:
                    boundary = choices[idx]
                    g = bisect_right(graphemes, boundary) - 1
                    if g >= 0 and graphemes[g] > pos:
                        end = graphemes[g]
                        break
        line = text[pos:end].strip()
        if line:
            cues.append(Cue(offsets[pos], line))
        pos = end
    return cues


def _caption_width(widget, height=15):
    """SwiftUI fixedSize on an immutable caption; never measure manuscript text here."""
    text = widget.text()
    width = WIDTHS.get((text, height))
    if not width:
        return widget.fontMetrics().horizontalAdvance(text)
    if text.isascii():
        face = widget.font()
        advance = QFontMetricsF(face).horizontalAdvance(text)
        extra = (width - advance) / len(text)
        if -.6 < extra < 1:
            face.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, floor(extra * 64) / 64)
            widget.setFont(face)
    return width


class _PromptButton(Action):
    """EditorPrimaryButtonStyle and EditorGhostButtonStyle in StudioPrompter."""
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.track_only = True
        self.disabled_opacity = .4 if self.kind == "primary" else .44
        self._fade = ui_motion.Motion(self, "hover", lambda _: self.update())
        self.setFixedWidth(_caption_width(self) + self.padding * 2)

    def enterEvent(self, event):
        super().enterEvent(event)
        self._fade.play(1.)

    def leaveEvent(self, event):
        super().leaveEvent(event)
        self._fade.play(0.)

    def draw_background(self, p):
        path = rounded_path(QRectF(self.rect()), self.radius)
        amount = self._fade.current if self.isEnabled() else 0.
        if self.kind == "primary":
            p.fillPath(path, QColor(self.c.accent))
            p.fillPath(path, ink("#000000", .18 if self.isDown() else .12*amount))
        else:
            self.color = ink(self.c.title, .82 + .18*amount) if self.isEnabled() else self.c.mark
            p.fillPath(path, ink(self.c.title, .1 if self.isDown() else .055*amount))


class StudioPrompter(QWidget):
    """Only the camera preview is overlaid. The camera stream remains clean."""

    excluded = True

    def __init__(self, shell):
        super().__init__(shell.studio.canvas)
        self.shell, self.prefs = shell, shell.prefs
        self.c, self.t = c, t = shell.theme, shell.t
        self.setObjectName("studio.prompter")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)
        self._anchor = None
        self._moved = False
        self._menu = None
        self._follower = None
        self._follow_disabled = False
        self._warning = False
        self._unavailable = False
        self._hovered = False
        self._generation = 0
        self._waiting = False
        self.lines = []
        self.index = 0
        self._prior = 0
        self._movement = ui_motion.Motion(self, "prompter", lambda _: self.update(), start=1.)
        self._reflow = QTimer(self, interval=80, singleShot=True)
        self._reflow.timeout.connect(lambda: self._layout_lines(self.offset))
        self._offsets = []
        self._position = 0
        self._take_offset = None
        self.count = self.prefs.get("memo_lines")
        self.warn = self.prefs.get("memo_warning")
        self._shade = QWidget(self.parentWidget())
        self._shade.setStyleSheet("background:rgba(0,0,0,41);")
        self._shade.stackUnder(self)
        self._shade.hide()
        self.destroyed.connect(self._shade.deleteLater)
        self._shadow = QGraphicsDropShadowEffect(self)
        self._shadow.setColor(ink("#000000", (.45 if c.dark else .12) * .6))
        self.setGraphicsEffect(self._shadow)
        self.editor = ScriptEditor(self,c,17)
        # The original editor overlays a non-interactive placeholder at
        # (19,14); it does not inherit the manuscript's paragraph spacing.
        self.placeholder = label(t("写下或粘贴要讲的内容…", "Write or paste your talking points…"),
                                 c.secondary, 17, 400, wrap=True)
        self.placeholder.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.placeholder.setParent(self.editor)
        self.placeholder.setAlignment(LEFT)
        set_name(self.editor, "studio.script", t("提词器文稿", "Script"))
        text = self.prefs.get("memo")
        self.editor.setPlainText(text)
        self.editor.textChanged.connect(self._typed)
        self.editor.installEventFilter(self)
        self._save_timer = QTimer(self, interval=300, singleShot=True)
        self._save_timer.timeout.connect(self.save)
        self.editing = not text.strip()

        def control(name, title, icon, fn):
            b = Action(c, icon=icon, fn=fn, parent=self, name="studio.prompt."+name,
                       width=24, height=24, tip=title, isize=14, padding=4)
            b.color = "#FFFFFF"
            return b

        self.previous = control("previous", t("上一行","Previous Line"), "up", lambda: self.step(-1))
        self.next = control("next", t("下一行","Next Line"), "down", lambda: self.step(1))
        self.edit = control("edit", t("编辑稿件","Edit Script"), "pencil", self.begin_editing)
        self.title = label(t("编辑稿件","Edit Script"), c.title, 17, 600)
        self.title.setParent(self)
        _caption_width(self.title, 20)
        self.options = Action(c, icon="sliders", fn=self._options, parent=self, width=24, height=28, isize=15,
                              tip=t("提词设置","Prompter Settings"), name="studio.prompt.settings")
        self.rows = label(t("显示行数", "Visible lines"), c.title, 12, 500)
        self.rows.setParent(self)
        self.rows.setFixedWidth(_caption_width(self.rows))
        self.choices = Segments(c, [(i,str(i)) for i in (1,2,3)], self.count, self._rows,
                                parent=self, name="studio.prompt.lines", height=30, size=13)
        self.choices.setFixedWidth(98)
        self.choices.setAccessibleName(self.rows.text())
        self.read = _PromptButton(c, t("从光标处读","Read from Cursor"), fn=lambda: self.finish_editing(True),
                                  parent=self, name="studio.prompt.read", height=28, size=12)
        self.done = _PromptButton(c, t("完成","Done"), fn=self.finish_editing, parent=self,
                                  kind="primary", name="studio.prompt.done", height=28, size=12, weight=600, padding=13)
        self.read.setEnabled(bool(text))
        self.placeholder.setVisible(not text)
        self._edit_widgets = [self.editor, self.title, self.options, self.rows, self.choices, self.read, self.done]
        self._read_widgets = [self.previous, self.next, self.edit]
        self._shown()
        if not self.editing:
            self._layout_lines(0)

    @property
    def offset(self):
        return self.lines[self.index].offset if self.lines else 0

    def present(self, activate=False):
        self.show()
        self.raise_()
        if activate:
            (self.editor if self.editing else self).setFocus()

    def _shown(self):
        for child in self._edit_widgets:
            child.setVisible(self.editing)
        for child in self._read_widgets:
            child.setVisible(not self.editing)
        canvas = self.parentWidget()
        cw, ch = canvas.width(), canvas.height()
        self._shade.setGeometry(canvas.rect())
        self._shade.setVisible(self.editing and self.isVisible())
        self._shadow.setEnabled(self.editing)
        if self.editing:
            scale = self.devicePixelRatioF()
            self._shadow.setBlurRadius(40*scale)
            self._shadow.setOffset(0, -8*scale)
        self.cue_width = min(max(round(cw*.52), 290), 544, cw-16)
        self.cue_font = min(clamp(self.prefs.get("memo_size"),16,40), max(12, floor((ch-72)/(self.count*1.32))))
        self.cue_height = ceil(self.cue_font * 1.32)
        if self.editing:
            w, h = min(660, max(500,round(cw*.69)),cw-20), min(480,max(310,ceil(ch*.84)),ch-14)
            self.setGeometry((cw-w)//2, (ch-h)//2, w, h)
            self.title.setGeometry(18, 10 if self.title.text().isascii() else 12, w-36, 26)
            self.rows.adjustSize()
            x = 18+24+6+self.rows.width()+6
            right = w-18-self.done.width()-6-self.read.width()
            bottom = h-41
            top = bottom - (33 if x+self.choices.width()+22 > right else 0)
            self.options.move(18,top)
            self.rows.move(48,top+(28-self.rows.height())//2-int(self.rows.text().isascii()))
            self.choices.move(x,top-1)
            self.read.move(right,bottom)
            self.done.move(w-18-self.done.width(),bottom)
            self.editor.setGeometry(18,46,w-36,max(20,top-56))
            available = max(1, w-74)
            lines = max(1, ceil(WIDTHS.get((self.placeholder.text(),20),0)/available))
            self.placeholder.setGeometry(19,14,available,lines*20)
        else:
            w = self.cue_width
            h = self.count * self.cue_height + 36 + (19 if self._warning or self._unavailable else 0)
            self.travel_x, self.travel_y = max(0,cw-w-16), max(0,ch-h-16)
            x, y = self.prefs.get("memo_x"),self.prefs.get("memo_y")
            self.setGeometry(8+round(self.travel_x*(clamp(x,0,1) if isfinite(x) else .5)),
                             8+round(self.travel_y*(clamp(y,0,1) if isfinite(y) else .04)),w,h)
            self.previous.move(18,1)
            self.next.move(44,1)
            self.edit.move(w-42,1)
        self._buttons()
        self.update()

    def _buttons(self):
        self.previous.setEnabled(not self._waiting and self.index > 0)
        self.next.setEnabled(not self._waiting and self.index+1 < len(self.lines))
        mic = (self.shell.live_microphone() if self.shell.phase in ("recording","paused")
               else self.prefs.get("microphone"))
        opacity = 1. if (self._hovered or self._unavailable or not mic) else .45
        for button in (self.previous,self.next):
            if getattr(button,"view_opacity",1.) != opacity:
                button.view_opacity = opacity
                button.update()
        if self.lines:
            self.setAccessibleName(self.lines[self.index].text)

    def enterEvent(self, event):
        self._hovered = True
        self._buttons()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self._buttons()
        super().leaveEvent(event)

    def resize_for_canvas(self):
        self._shown()
        if not self.editing:
            self._reflow.start()

    def _layout_lines(self, requested, anchor=None):
        self._reflow.stop()
        self._generation += 1
        token = self._generation
        value = self.editor.toPlainText()
        self._waiting = True
        self._buttons()
        width, face = self.cue_width - 36, font(self.cue_font, 600)

        def apply(result, error=None):
            if self.shell.memo is not self and len(value) > 8192:
                return
            if token != self._generation:
                return
            self._waiting = False
            self.lines = result or []
            self._offsets = [line.offset for line in self.lines]
            index = max(0, bisect_right(self._offsets, requested)-1)
            if anchor and self.lines and self.lines[index].text != anchor:
                candidates = [i for i, line in enumerate(self.lines) if line.text == anchor]
                if candidates:
                    index = min(candidates,key=lambda i:abs(self.lines[i].offset-requested))
            self.seek(index, animated=False)

        if len(value) > 8192:
            self.shell.jobs.run(lambda:reading_lines(value,width,face),apply,catalogue=True)
        else:
            apply(reading_lines(value,width,face))

    def begin_editing(self):
        self._reflow.stop()
        self._end_follow()
        self._generation += 1
        self.editing = True
        self._shown()
        cursor = self.editor.textCursor()
        cursor.setPosition(min(self.offset,self.editor.document().characterCount()-1))
        self.editor.setTextCursor(cursor)
        self.editor.ensureCursorVisible()
        self.editor.setFocus()

    def finish_editing(self, at_cursor=False):
        requested = self.editor.textCursor().selectionStart() if at_cursor else self.offset
        anchor = self.lines[self.index].text if self.lines and not at_cursor else None
        self.editing = False
        self._follow_disabled = False
        self._warning = self._unavailable = False
        self.save()
        self._shown()
        self._layout_lines(requested,anchor)
        self.setFocus()

    def _typed(self):
        empty = self.editor.document().isEmpty()
        self.read.setEnabled(not empty)
        self.placeholder.setVisible(empty)
        self._save_timer.start()

    def save(self):
        self._save_timer.stop()
        self.prefs.set("memo", self.editor.toPlainText())

    def _rows(self, value):
        self.count = value
        self.prefs.set("memo_lines",value)

    def _options(self):
        from studio.editor_tools import EditorActionMenu
        from studio.popover import EditorPopover
        def toggle():
            self.warn = not self.warn
            self.prefs.set("memo_warning",self.warn)
        if self._menu is not None:
            self._menu.close()
            return
        content = EditorActionMenu(self.options.accessibleName(), [
            (self.t("偏离稿件时提示","Warn When Off Script"), toggle, "", self.warn)])
        self._menu = EditorPopover(self.options,content,edge="top")
        self._menu.dismissed.connect(lambda: setattr(self, "_menu", None))
        self.shell.exclude(self._menu)
        self._menu.popup()
        content.setFocus(Qt.FocusReason.PopupFocusReason)

    def step(self, step):
        if not self.editing and self.lines and not self._waiting:
            self.seek(self.index+step)
            self.setFocus()

    def begin_take(self):
        self._take_offset = self.offset

    def abandon_take(self):
        """StudioPrompter restores the reading line on abandon and retake."""
        self._end_follow()
        self._follow_disabled = False
        self._warning = self._unavailable = False
        self._shown()
        if self._take_offset is not None:
            self.seek(bisect_right(self._offsets, self._take_offset) - 1, animated=False)
        self._take_offset = None

    def _change_line(self, index, animated):
        self._prior = self.index
        self.index = max(0,min(index,len(self.lines)-1))
        animated = animated and self._prior != self.index and not self.c.reduced and self.isVisible()
        self._movement.play(start=0. if animated else 1.)

    def seek(self, index, *, animated=True):
        self._change_line(index, animated)
        self._position = self.offset
        if self._follower is not None:
            self._follower.seek(self.offset)
        if self._warning:
            self._warning = False
            self._shown()
        self._buttons()
        self.update()

    def follow(self, recorder):
        if (self._follow_disabled or self.editing or self._waiting or not self.lines
                or self.shell.phase != "recording" or not self.isVisible() or not self.shell.live_microphone(recorder)):
            return
        if self._follower is None:
            if not getattr(recorder,"microphone_window",None):
                return
            feed = recorder.microphone_window()
            if feed is None:
                self._follow_failed()
                return
            try:
                from speech.prompter import Follower
                settings = self.shell.settings
                self._follower = Follower(feed,self.editor.toPlainText(),self._position,
                    model=settings.value("speech/model",""),program=settings.value("speech/python","")).start()
            except Exception:
                feed.close()
                self._follow_failed()
            return
        if self._follower.done.is_set():
            failed = self._follower.failed
            self._end_follow()
            self._follow_disabled = True
            if failed:
                self._follow_failed()
            return
        warning = self.warn and bool(self._follower.script.off_script)
        if self._warning != warning:
            self._warning = warning
            self._shown()
        pos = self._follower.position
        if pos != self._position:
            self._position = pos
            index = max(0,bisect_right(self._offsets,pos)-1)
            if index != self.index:
                self._change_line(index, True)
            self._buttons()
            self.update()

    def _follow_failed(self):
        self._follow_disabled = self._unavailable = True
        self._warning = False
        self._shown()

    def _end_follow(self):
        if self._follower is not None:
            self._follower.stop()
            self._follower = None

    def showEvent(self, ev):
        self._shade.setVisible(self.editing)
        super().showEvent(ev)

    def hideEvent(self, ev):
        self._reflow.stop()
        if self._menu is not None:
            self._menu.close()
        self._shade.hide()
        self._end_follow()
        super().hideEvent(ev)

    def eventFilter(self,obj,ev):
        if obj is self.editor and ev.type() == QEvent.Type.KeyPress:
            if ev.key() == Qt.Key.Key_Escape or (ev.key() in (Qt.Key.Key_Return,Qt.Key.Key_Enter)
                                                and not ev.isAutoRepeat() and
                                                ev.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
                                                == Qt.KeyboardModifier.ControlModifier):
                self.finish_editing()
                return True
        return super().eventFilter(obj,ev)

    def mousePressEvent(self, ev):
        if self.editing or ev.button()!=Qt.MouseButton.LeftButton:
            return
        if not self.lines:
            self.begin_editing()
        else:
            self._anchor = ev.position().toPoint()
            self._moved = False
            self.setFocus()
        ev.accept()

    def mouseMoveEvent(self,ev):
        if self._anchor is None:
            return
        delta = ev.position().toPoint()-self._anchor
        if not self._moved and delta.x()**2 + delta.y()**2 < 16:
            return
        self._moved = True
        point = self.pos()+delta
        self.move(clamp(point.x(),8,8+self.travel_x),clamp(point.y(),8,8+self.travel_y))

    def mouseReleaseEvent(self,ev):
        if self._anchor is not None:
            self._anchor = None
            if not self._moved:
                return
            if self.travel_x:
                self.prefs.set("memo_x",(self.x()-8)/self.travel_x)
            if self.travel_y:
                self.prefs.set("memo_y",(self.y()-8)/self.travel_y)

    def paintEvent(self,ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w = self.width()
        bounds = QRectF(self.rect())
        radius = 14 if self.editing else 12
        path = rounded_path(bounds, radius)
        border = rounded_path(bounds.adjusted(.5,.5,-.5,-.5), radius-.5)
        if self.editing:
            p.fillPath(path,QColor(self.c.tools))
            hairline = ink(self.c.title,.1)
            p.strokePath(border,QPen(hairline,1))
            p.fillRect(18,45,w-36,1,hairline)
            p.fillRect(18,self.options.y()-10,w-36,1,hairline)
        else:
            p.fillPath(path,ink("#000000",self.prefs.get("memo_opacity")*.008))
            p.strokePath(border,QPen(ink("#FFFFFF",.15),1))
            p.fillPath(rounded_path(QRectF(w/2-13,11,26,3),1.5),ink("#FFFFFF",.36))
            self._draw_lines(p,w)
            if self._warning or self._unavailable:
                p.setFont(font(11))
                p.setPen(ink("#FFFFFF",.8))
                message = (self.t("跟读暂不可用，可手动翻行","Speech following is unavailable. Use the arrows to advance.")
                           if self._unavailable else
                           self.t("未对上稿，可从附近一句接着读","Off script. Resume from a nearby line."))
                p.drawText(QRectF(18,self.height()-29,w-36,19),LEFT,
                           p.fontMetrics().elidedText(message,Qt.TextElideMode.ElideRight,w-36))
        p.end()

    def _draw_lines(self, p, width):
        height = self.cue_height
        if not self.lines:
            p.setFont(font(13,400))
            p.setPen(QColor("#ffffff"))
            p.drawText(QRectF(18,26,width-36,height), LEFT, self.placeholder.text())
            return
        # StudioPrompter keys the visible rows by script index. Shared lines
        # move between rows; an entering or leaving line fades in its own slot.
        start = self.index-int(self.count>=3)
        prior = self._prior-int(self.count>=3)
        progress = self._movement.current
        current = range(start,start+self.count)
        previous = range(prior,prior+self.count) if progress<1. else current
        p.save()
        p.setClipRect(QRectF(18,26,width-36,self.count*height))
        for idx in sorted(set(current).union(previous)):
            if not 0 <= idx < len(self.lines):
                continue
            if idx in current and idx in previous:
                row, opacity = idx - (prior*(1-progress)+start*progress), 1.
            elif idx in current:
                row, opacity = idx-start, progress
            else:
                row, opacity = idx-prior, 1-progress
            active = idx == self.index
            p.setFont(font(self.cue_font,600 if active else 400))
            p.setPen(ink("#FFFFFF", opacity * (1 if active else .68)))
            p.drawText(QRectF(18,24+row*height,width-36,height), LEFT, self.lines[idx].text)
        p.restore()
