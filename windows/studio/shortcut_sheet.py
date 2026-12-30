"""The editor and Settings share one searchable, immediately applied shortcut reference."""
from __future__ import annotations

from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFontMetrics, QFontMetricsF, QKeySequence, QPainter, QPen, QTextLayout, QTextOption
from PySide6.QtWidgets import (QAbstractButton, QFrame, QLabel, QLineEdit, QScrollArea,
                               QSizePolicy, QWidget)

from .app_dialog import DialogButton, DocumentSheet, alpha, identify, text_label
from .measurements import data, measured, ui
from .keymap import ACTIONS, bindings, key_label, portable, resolve
from .theme import col, font, icon, ink, row, tool, tr


# The source action identifiers also serve as accessibility IDs. Runtime
# actions retain their established editor names and Windows preference keys.
EDITABLE = {
    "split": ("split", "在播放头切开片段"),
    "marker": ("marker", "在播放头添加或移除录制标记"),
    "delete": ("remove", "删除当前选中项"),
    "trim_left": ("trimBefore", "向前修剪，移除播放头前的部分"),
    "trim_right": ("trimAfter", "向后修剪，移除播放头后的部分"),
    "select": ("select", "选择工具"),
    "cut": ("blade", "切割工具"),
    "hand": ("hand", "平移时间线"),
    "snap": ("snap", "开启或关闭吸附"),
    "fit": ("fit", "显示完整时间线"),
    "play": ("play", "播放 / 暂停"),
    "focus_preview": ("focus", "专注预览，按 Esc 返回"),
    "prev": ("previousFrame", "后退 1 帧"),
    "next": ("nextFrame", "前进 1 帧"),
    "prev_five": ("backFive", "后退 5 帧"),
    "next_five": ("forwardFive", "前进 5 帧"),
    "prev_cut": ("previousCut", "上一个剪辑点"),
    "next_cut": ("nextCut", "下一个剪辑点"),
    "duplicate": ("duplicate", "在所选片段后制作副本"),
    "copy": ("copy", "复制所选片段"),
    "cut_selection": ("cut", "剪切所选片段"),
    "paste": ("paste", "在指针或播放头位置粘贴片段"),
    "paste_attrs": ("pasteAttributes", "选择要粘贴的属性，保留同类片段的时间和素材"),
    "export_selected": ("exportSelection", "导出选中的主片段范围"),
}

GROUPS = (
    ("剪辑", "scissors", (
        "split", "marker", "delete", "trim_left", "trim_right", "select", "cut", "hand", "snap", "fit",
        ("拖动时间尺上方的留白", "框选片段，横拖刻度可定位播放头"),
        ("Alt 点击或拖动标记", "展开为范围"),
        ("双击范围标记", "编辑标记名称"),
        ("← ↑ ↓ →（裁切）", "按像素移动选区，按住 Shift 移动 10 像素"),
        ("Space（裁切）", "预览选区，再按继续裁切"),
        ("拖动中按 Alt / Ctrl", "临时关闭吸附"),
        ("Shift / Ctrl 点击主片段", "连续选择 / 增减选择主片段"),
        ("Alt 点击主片段", "在点击处直接切分"),
        ("悬停剪切缝", "合并或还原该处剪切"),
    )),
    ("播放与浏览", "play", (
        "play", "focus_preview", "prev_cut", "next_cut", "prev", "next", "prev_five", "next_five",
        ("悬停时间线", "预览所指帧，不移动播放头"),
        ("拖动总览条", "快速定位播放头与可视范围"),
        ("滚轮 / 捏合", "以指针为锚缩放时间线"),
    )),
    ("运镜与轨道", "layers", (
        "duplicate", "copy", "cut_selection", "paste", "paste_attrs",
        ("拖动缩放轨空白", "创建缩放片段"),
        ("拖动运动轨空白", "创建屏幕 3D / 摄像运动"),
        ("双击同步轨空白", "添加摄像头同步点"),
    )),
    ("通用", "keyboard", (
        ("undo", "撤销"), ("redo", "重做"), ("open", "打开项目"), ("export", "导出成片"),
        "export_selected", ("sidebar", "显示 / 隐藏素材面板"), ("import_project", "导入录屏项目"),
        ("find_asset", "在素材面板搜索"), ("shortcuts", "快捷键速查"), ("settings", "设置"),
        ("assistant", "让 AI 修改…"), ("back", "返回上一级设置"),
        ("canvas_paste", "粘贴剪贴板图片为贴图"), ("双击分栏柄", "恢复面板默认尺寸"),
        ("Esc", "取消裁切 / 中止时间线拖动"),
    )),
    ("录制取景", "record", (
        ("Tab / Shift+Tab", "换选可见窗口，按 Enter 确认"),
        ("1 / 2 / 3 / 4 / 5", "自由 / 横屏 / 正方形 / 竖屏 / 4∶3"),
        ("R", "清空录制选区"), ("Alt 拖动", "从选区内部重新框选"),
        ("← ↑ ↓ →", "按像素移动选区，按住 Shift 移动 10 像素"),
        ("Esc", "撤回当前拖动，再按退出取景"), ("recording_marker", "录制时添加标记"),
    )),
)


def _caption(text):
    return tr(text)


def _mark(kind, size, color):
    label = QLabel()
    label.setFixedSize(size, size)
    label.setPixmap(icon(kind,size,color).pixmap(QSize(size,size),label.devicePixelRatioF()))
    return label


class _Restore(DialogButton):
    def _font(self):
        return font(12)

    def sizeHint(self):
        return QSize(QFontMetrics(self._font()).horizontalAdvance(self.text())+20,28)


def _pretty(seq):
    return key_label(seq) if seq else tr("未设置")


def _allowed(combination):
    key = combination.key().value
    return ((ord("A") <= key <= ord("Z")) or (ord("0") <= key <= ord("9")) or
            Qt.Key.Key_F1.value <= key <= Qt.Key.Key_F12.value or
            key in (Qt.Key.Key_Space, Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Down, Qt.Key.Key_Up,
                    Qt.Key.Key_Delete, Qt.Key.Key_Backspace, Qt.Key.Key_Insert, Qt.Key.Key_Home,
                    Qt.Key.Key_End, Qt.Key.Key_PageUp, Qt.Key.Key_PageDown) or
            key in map(ord, "=-[];',./\\\x60")) and not (
                combination.keyboardModifiers() & (Qt.KeyboardModifier.MetaModifier |
                                                  Qt.KeyboardModifier.GroupSwitchModifier))


class _Binding:
    def __init__(self, value):
        self.setKeySequence(value)

    def keySequence(self):
        return QKeySequence(self.value)

    def setKeySequence(self, value):
        self.value = portable(value)


def _draw_caption(p, area, text, listening=False):
    face=font(12,mono=not listening)
    metrics=QFontMetricsF(face)
    # Allow for overhanging glyphs without stretching narrow key names.
    bounds=metrics.tightBoundingRect(text)
    left=min(0.,bounds.left())
    width=max(metrics.horizontalAdvance(text),bounds.right())-left
    if not width or area.width()<=0:
        return
    p.save()
    p.setFont(face)
    p.setPen(QColor(ink.focus if listening else ink.secondary))
    p.translate(area.center())
    p.scale(min(1.,area.width()/width),1)
    p.drawText(QPointF(-width/2-left,metrics.capHeight()/2),text)
    p.restore()


class _Caption(QLabel):
    def __init__(self, value, chip=None):
        super().__init__(value,chip)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setFont(font(12,mono=True))
        self.set_value(value)

    def set_value(self, value):
        self.setText(value)
        size=ui()["shortcutLabels"].get(value)
        self._advance=size[0] if size and size[0] else self.fontMetrics().horizontalAdvance(value)+1
        self.setFixedSize(self._advance,15)
        chip = self.parentWidget()
        if chip:
            chip.setFixedSize(max(22,self.width()+12),20)
            self.move((chip.width()-self.width())//2,3)

    def measuredPaintWidth(self):
        return self._advance

    def paintArea(self):
        # Reserve one Qt fixed-point unit for the antialiasing fringe.
        return QRectF(0,0,self.measuredPaintWidth(),self.height()).adjusted(1/64,0,-1/64,0)

    def paintEvent(self, event):
        with QPainter(self) as p:
            _draw_caption(p,self.paintArea(),self.text())


class _KeyCap(QAbstractButton):
    def __init__(self, owner, command):
        super().__init__()
        self.listening = self.modified = False
        self.reference = owner
        self.command = command
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setAccessibleName(_caption(EDITABLE[command][1]))
        identify(self,"editor.shortcuts."+EDITABLE[command][0])
        self.clicked.connect(self.toggle_listening)

    def toggle_listening(self):
        self.reference.listen(None if self.listening else self.command)

    def update_value(self, label, listening, modified):
        self.listening, self.modified = listening, modified
        self.setText(label)
        self.setAccessibleDescription(label)
        self.updateGeometry()
        self.update()

    def sizeHint(self):
        width=max(32,self.cap_width())
        if not self.listening and not self.modified and (self.command!="paste_attrs" or " / " in self.text()):
            key="editor.shortcuts."+EDITABLE[self.command][0]
            width=max(width,measured(key,width,28)[0])
        return QSize(width,28)

    def cap_width(self):
        if self.listening and self.text()==_caption("按下新快捷键…"):
            return measured("editor.shortcuts.listening",
                            QFontMetrics(font(12)).horizontalAdvance(self.text())+14,28)[0]
        if not self.listening and self.text().isascii():
            advance=data()["typography"]["en"]["mono"]["12"]
            return max(22,round(advance*len(self.text()))+12)
        return max(22,QFontMetrics(font(12,mono=not self.listening)).horizontalAdvance(self.text())
                   + (14 if self.listening else 12))

    def event(self, event):
        if self.listening and event.type() == QEvent.Type.ShortcutOverride:
            event.accept()
            return True
        return super().event(event)

    def focusOutEvent(self, event):
        if self.listening:
            self.reference.listen(None)
        super().focusOutEvent(event)

    def keyPressEvent(self, event):
        if not self.listening:
            if event.key() in (Qt.Key.Key_Return,Qt.Key.Key_Enter):
                self.toggle_listening()
                return
            return super().keyPressEvent(event)
        event.accept()
        if event.isAutoRepeat() or event.key() in (Qt.Key.Key_Control,Qt.Key.Key_Alt,
                                                   Qt.Key.Key_Shift,Qt.Key.Key_Meta):
            return
        if event.key() == Qt.Key.Key_Escape:
            self.reference.listen(None)
        else:
            self.reference.capture(self.command,event.keyCombination())

    def keyReleaseEvent(self, event):
        if self.listening:
            event.accept()
        else:
            super().keyReleaseEvent(event)

    def paintEvent(self, _):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(Qt.PenStyle.NoPen)
            if self.underMouse() or (self.hasFocus() and not self.listening):
                p.setBrush(alpha(ink.title,.1 if self.isDown() else .055))
                p.drawRoundedRect(QRectF(self.rect()),6,6)
            height = 24 if self.listening else 20
            width = min(self.width(),self.cap_width())
            area = QRectF(self.width()-width,(self.height()-height)/2,width,height)
            p.setBrush(alpha(ink.action,.10) if self.listening else alpha(ink.title,.08))
            if self.modified and not self.listening:
                p.setPen(QPen(alpha(ink.focus,.60),1))
            p.drawRoundedRect(area.adjusted(.5,.5,-.5,-.5),5,5)
            pad=7 if self.listening else 6
            text_area=area.adjusted(pad,0,-pad,0)
            if not self.listening and len(self.text())==1:
                advance=data()["typography"]["en"]["mono"]["12"]
                text_area.setWidth(min(text_area.width(),advance))
                text_area.moveCenter(area.center())
            _draw_caption(p,text_area,self.text(),self.listening)


class _ShortcutName(QLabel):
    """13pt appUI text with the 16pt line box from EditorShortcutReference."""
    def __init__(self, title):
        from recorder.widgets import measured_line
        super().__init__(title)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setWordWrap(True)
        self.setFont(font(13))
        self.setStyleSheet("background:transparent;border:0;padding:0;")
        self.native_width = measured_line(self,16,fixed=False)

    def _lines(self, width):
        result = QTextLayout(self.text(),self.font(),self)
        options = QTextOption()
        # QTextLayout includes the last glyph's right bearing in the wrap
        # decision, even when the complete advance fits the original bounds.
        fits = width >= self.sizeHint().width()
        options.setWrapMode(QTextOption.WrapMode.NoWrap if fits else
                            QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        result.setTextOption(options)
        result.beginLayout()
        y=0
        while (line:=result.createLine()).isValid():
            line.setLineWidth(max(1,width))
            line.setPosition(QPointF(0,y+round((16-line.height())/2)))
            y+=16
        result.endLayout()
        return result

    def minimumSizeHint(self):
        return QSize(1,16)

    def sizeHint(self):
        return QSize(self.native_width or self.fontMetrics().horizontalAdvance(self.text())+1,16)

    def heightForWidth(self,width):
        return self._lines(width).lineCount()*16

    def paintEvent(self,event):
        lines=self._lines(self.width())
        with QPainter(self) as painter:
            painter.setPen(QColor(ink.body))
            if lines.lineCount()==1:
                painter.scale(min(1., self.width()/max(1., lines.lineAt(0).naturalTextWidth())),1)
            lines.draw(painter,QPointF(0,(self.height()-lines.lineCount()*16)//2))


class _ShortcutRule(QFrame):
    def paintEvent(self,event):
        # SettingsGroup uses a half-point bottom overlay. The original
        # single-scale capture contains no whole row of divider pixels.
        if self.devicePixelRatioF()>=2:
            with QPainter(self) as painter:
                painter.fillRect(QRectF(0,.5,self.width(),.5),alpha(ink.title,.10))


class ShortcutReference(QWidget):
    changed = Signal()

    def __init__(self, parent, settings, *, shell=None):
        from recorder.widgets import group_heading, measured_line
        super().__init__(parent)
        self.settings = settings
        self.recorder = shell
        self.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Preferred)
        self.defaults = bindings(None)
        self.fields = {k:_Binding(seq) for k,seq in bindings(settings).items()}
        self.listening = None
        self.controls, self.hints, self.sections = {}, {}, []
        layout = col(self,0,0)
        search = QFrame()
        search.setFixedHeight(32)
        search.setObjectName("shortcutSearch")
        search.setStyleSheet("QFrame#shortcutSearch{border-radius:9px;background:"+
                             alpha(ink.title,.058).name(QColor.NameFormat.HexArgb)+";}")
        search_row = row(search,(10,0,10,0),7)
        search_row.addWidget(_mark("search",15,ink.secondary))
        self.query = QLineEdit()
        self.query.setPlaceholderText(tr("搜索快捷键或操作"))
        self.query.setStyleSheet("QLineEdit,QLineEdit:focus{font-size:13px;background:transparent;border:0;padding:0;}")
        if ink.language=="zh":
            self.query.setFixedHeight(16)
        self.query.textChanged.connect(self.filter)
        search_row.addWidget(self.query,1)
        self.clear_search = tool("close","清除搜索",self.query.clear,20,13,ink.secondary)
        self.clear_search.hide()
        search_row.addWidget(self.clear_search)
        layout.addWidget(search)
        layout.addSpacing(8)
        hint = row(gap=8)
        instructions = text_label(tr("点击按键可更改快捷键，按 Esc 取消"),11,color=ink.secondary,wrap=True)
        if measured_line(instructions,14) is not None:
            hint.addWidget(instructions)
            hint.addStretch()
        else:
            hint.addWidget(instructions,1)
        self.restore = _Restore("恢复默认",self.reset,"ghost",sheet=True)
        self.restore.setFixedHeight(28)
        hint.addWidget(self.restore)
        layout.addLayout(hint)
        self.empty = text_label(tr("没有匹配的快捷键"),11,color=ink.secondary)
        self.empty.setContentsMargins(0,20,0,0)
        self.empty.hide()
        layout.addWidget(self.empty)
        for title, symbol, entries in GROUPS:
            section = QWidget()
            group = col(section,(0,14,0,0),0)
            head = row(gap=7)
            mark = _mark(symbol,17,ink.title)
            heading = text_label(tr(title),14,600)
            combined = group_heading(mark,heading,24)
            if combined is None:
                head.addWidget(mark)
                heading.setMinimumHeight(24)
                head.addWidget(heading,1)
            else:
                head.addWidget(combined)
                head.addStretch()
            group.addLayout(head)
            group.addSpacing(13)
            rows = []
            for entry in entries:
                key = entry if isinstance(entry,str) else None
                title_ = _caption(EDITABLE[key][1] if key else entry[1])
                item = QWidget()
                item.setMinimumHeight(34)
                container = col(item,0,0)
                stack = row(gap=12)
                name = _ShortcutName(title_)
                stack.addWidget(name,0,Qt.AlignmentFlag.AlignVCenter)
                stack.addStretch(1)
                if key:
                    cap = self.controls[key] = _KeyCap(self,key)
                    chip = cap
                else:
                    if entry[0] == "recording_marker":
                        value = _pretty(self._recording_keys()["marker"])
                    elif entry[0] == "canvas_paste":
                        value = self._canvas_key()
                    elif entry[0] in ACTIONS:
                        value = _pretty(self.fields[entry[0]].value)
                    else:
                        value = _caption(entry[0])
                    chip = QFrame()
                    chip.setObjectName("shortcutCaption")
                    chip.setStyleSheet("QFrame#shortcutCaption{border-radius:5px;background:"
                                       +alpha(ink.title,.08).name(QColor.NameFormat.HexArgb)+";}")
                    cap = _Caption(value,chip)
                    if entry[0] == "canvas_paste":
                        self.canvas_key = cap
                    if entry[0] == "back":
                        self.back_key = cap
                stack.addWidget(chip)
                container.addLayout(stack)
                if key:
                    note = self.hints[key] = text_label("",11,color=ink.secondary,wrap=True)
                    note.setAlignment(Qt.AlignmentFlag.AlignRight)
                    note.setContentsMargins(0,0,0,6)
                    note.hide()
                    container.addWidget(note)
                group.addWidget(item)
                rows.append((item,title_,cap))
            group.addSpacing(13)
            divider = _ShortcutRule()
            divider.setFixedHeight(1)
            group.addWidget(divider)
            layout.addWidget(section)
            self.sections.append((section,tr(title),rows))
        self.sync()

    def filter(self, text):
        term = text.strip().casefold()
        self.clear_search.setVisible(bool(text))
        visible = False
        for group,title,rows in self.sections:
            all_rows = not term or term in title.casefold()
            matched = False
            for widget,name,cap in rows:
                show = all_rows or term in name.casefold() or term in cap.text().casefold()
                widget.setVisible(show)
                matched |= show
            group.setVisible(matched)
            visible |= matched
        self.empty.setVisible(not visible)
        self.updateGeometry()

    def _canvas_key(self):
        return _caption("Ctrl+V（画布）").replace("Ctrl+V", _pretty(self.fields["paste"].value))

    def sync(self):
        changed = False
        back = bindings(self.settings)["back"]
        if self.fields["back"].value != back:
            self.fields["back"].setKeySequence(back)
            self.back_key.set_value(_pretty(back))
        if self.canvas_key.text() != self._canvas_key():
            self.canvas_key.set_value(self._canvas_key())
        assigned = resolve({cmd:f.value for cmd,f in self.fields.items()})
        for key,control in self.controls.items():
            seq = self.fields[key].value
            edited = seq != self.defaults[key]
            changed |= edited
            capturing = self.listening == key
            if capturing:
                label = _caption("按新快捷键，Backspace 清除" if key=="marker" and seq else "按下新快捷键…")
            else:
                label = " / ".join(_pretty(k) for k,cmd in assigned.items()
                                   if cmd == key and (k != "Backspace" or k == seq)) or _pretty("")
            control.update_value(label,capturing,edited)
            self.hints[key].hide()
        self.restore.setEnabled(changed)
        if self.listening is None:
            self.filter(self.query.text())

    def listen(self, key):
        self.listening = key
        self.sync()
        if key:
            self.controls[key].setFocus(Qt.FocusReason.OtherFocusReason)

    def mousePressEvent(self, event):
        if self.listening:
            self.listen(None)
        super().mousePressEvent(event)

    def _recording_keys(self):
        from recorder.shortcuts import ACTIONS as recorder_actions
        from recorder.state import DEFAULTS
        shell = self.recorder
        if shell is not None and getattr(shell,"hotkeys",None):
            return {cmd:portable(shell.hotkeys.shortcut(cmd)) for cmd in recorder_actions}
        return {cmd:portable(self.settings.value("recorder/key/"+cmd,DEFAULTS["key/"+cmd]))
                for cmd in recorder_actions}

    def _reserved(self):
        reserved = set(self._recording_keys().values())
        reserved.update(("Ctrl+Space","Ctrl+0","Ctrl+Q","Ctrl+Shift+Z","Alt+F4"))
        if self.fields["back"].value != "Ctrl+[":
            reserved.add("Ctrl+[")
        return reserved

    def capture(self, key, combination):
        seq = QKeySequence(combination).toString()
        clear = key=="marker" and seq in ("Backspace","Del","Delete")
        duplicate = next((other for other,field in self.fields.items()
                          if other!=key and seq and field.value==seq),None)
        if clear:
            seq = ""
        elif (not _allowed(combination) or seq in self._reserved() or
              (seq in ("Del","Backspace") and key!="delete") or
              (duplicate and duplicate not in EDITABLE)):
            return self._error(key,tr("这个按键由系统或菜单使用，请换一个组合"))
        elif duplicate:
            return self._error(key,tr("已用于「%@」，请换一个组合").replace("%@",tr(EDITABLE[duplicate][1])))
        self.fields[key].setKeySequence(seq)
        if seq == self.defaults[key]:
            self.settings.remove("shortcuts/"+key)
        else:
            self.settings.setValue("shortcuts/"+key,seq)
        self.settings.sync()
        self.listen(None)
        self.changed.emit()



    def _error(self,key,message):
        self.hints[key].setText(message)
        self.hints[key].show()

    def reset(self):
        for key in EDITABLE:
            self.settings.remove("shortcuts/"+key)
            self.fields[key].setKeySequence(self.defaults[key])
        self.settings.sync()
        self.listen(None)
        self.changed.emit()



class Keys(DocumentSheet):
    def __init__(self, parent, settings):
        super().__init__(parent,"快捷键速查",484,radius=16,fill=ink.sheet)
        self.setFixedHeight(min(506,self.screen().availableGeometry().height()-32))
        self.settings = settings
        body = col(self,0,0)
        title = QWidget()
        title.setFixedHeight(52)
        head = row(title,(20,0,20,0),8)
        head.addWidget(_mark("keyboard",18,ink.title))
        head.addWidget(text_label(tr("快捷键速查"),15,600),1)
        self.close_button = tool("close","关闭",self.accept,30,14,ink.secondary)
        self.close_button.setAccessibleName(tr("关闭快捷键速查"))
        self.close_button.setStyleSheet(
            "QToolButton{border-radius:15px;background:"+alpha(ink.title,.05).name(QColor.NameFormat.HexArgb)+";}"
            "QToolButton:hover{background:"+alpha(ink.title,.10).name(QColor.NameFormat.HexArgb)+";}"
            "QToolButton:pressed{background:"+alpha(ink.title,.14).name(QColor.NameFormat.HexArgb)+";}")
        head.addWidget(self.close_button)
        body.addWidget(title)
        self.area = QScrollArea()
        self.area.setWidgetResizable(True)
        self.area.setFrameShape(QFrame.Shape.NoFrame)
        self.area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.area.setStyleSheet("QScrollArea,QScrollArea>QWidget>QWidget{background:transparent;border:0;}"
            "QScrollBar:vertical{width:15px;background:"+alpha(ink.title,.04).name(QColor.NameFormat.HexArgb)+";}"
            "QScrollBar::handle:vertical{margin:3px;border-radius:4px;min-height:28px;"
            "background:"+alpha(ink.title,.32).name(QColor.NameFormat.HexArgb)+";}")
        page = QWidget()
        content = col(page,(20,0,20,18),0)
        self.reference = ShortcutReference(page,settings,shell=getattr(getattr(parent,"host",None),"shell",None))
        self.reference.query.setStyleSheet(self.reference.query.styleSheet()+
                                           "QLineEdit,QLineEdit:focus{min-height:16px;max-height:16px;}")
        self.reference.query.setFixedHeight(16)
        self.reference.changed.connect(self._applied)
        self.fields = self.reference.fields
        content.addWidget(self.reference)
        content.addStretch()
        self.area.setWidget(page)
        body.addWidget(self.area)
        self.reference.query.setFocus(Qt.FocusReason.OtherFocusReason)

    def _applied(self):
        from .dialogs import hotkeys
        parent = self.parentWidget()
        if parent is not None and hasattr(parent,"_shortcuts"):
            parent._shortcuts = hotkeys(self.settings)
            if hasattr(parent,"refresh_shortcut_hints"):
                parent.refresh_shortcut_hints()

    def reset(self):
        self.reference.reset()

    def accept(self):
        # Compatibility for callers that pre-fill bindings before opening.
        # Interactive assignments already validate and persist at the key cap.
        from .dialogs import alerts
        occupied = self.reference._reserved()
        for field in self.fields.values():
            value = field.value
            if value and value in occupied:
                alerts(self,"快捷键重复",value)
                return
            occupied.add(value)
        self._applied()
        super().accept()
