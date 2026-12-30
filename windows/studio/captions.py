"""EditorTextLibrary and the per-cue and all-cue subtitle controls."""
from __future__ import annotations

from bisect import bisect_right
from copy import deepcopy
from functools import cmp_to_key, lru_cache

from PySide6.QtCore import (QCollator, QEvent, Qt, QPoint, QRectF, QSize, QSignalBlocker, QTimer,
                            Signal, QTextBoundaryFinder)
from PySide6.QtGui import QColor, QFontDatabase, QFont, QPainter, QPalette, QTextCursor, QTextOption
from PySide6.QtWidgets import (QFrame, QLabel, QLineEdit, QListWidget, QListWidgetItem,
                               QPlainTextEdit, QSizePolicy, QStyledItemDelegate,
                               QWidget)

from engine.native_core import subtitle_clean
from ui_motion import Motion,continuous
from .button_surfaces import install
from .committing_text import CommittingTextField
from .measurements import data, measured
from .measured_text import LineLabel, draw_line, _run
from .parameters import parameter_label
from .color_palette import color_popover, parse_hex
from .document import uid, clamp, finish, project_for_render
from .editor_tools import EditorActionMenu
from .inspector import CAPTION_STYLE, Inspector, ParameterSlider, TEXT_KEYS, ValueBox
from .popover import EditorPopover
from .theme import tr, ink, col, row, button, tool, icon, panel, scroll, label, line, font, glyph


def clean_text(text):
    return subtitle_clean(text or "")


def clock(t):
    """SubtitleSRTDisplay truncates hundredths, including at minute boundaries."""
    total = int(max(0., t) * 100)
    return f"{total // 6000:02d}:{total // 100 % 60:02d}.{total % 100:02d}"


class _CueTime(LineLabel):
    """AXStaticText widths in editor-caption-style: 57 / 111 pt."""
    def __init__(self,value="",*,interval=False):
        super().__init__(value,11 if interval else 13,400,ink.mark)
        self.interval=interval

    def paintEvent(self,event):
        value=self.text()
        if not value:
            return
        natural=_run(value,self.point_size,self.weight)[-1]
        if not natural:
            return
        if self.interval:
            target=111 if len(value)==19 else natural
        else:
            target=57 if len(value)==8 else natural
        with QPainter(self) as painter:
            painter.setPen(QColor(self.tone))
            painter.scale(min(self.width(),target)/natural,1.)
            draw_line(painter,QRectF(0,0,natural,self.height()),value,self.point_size,self.weight)


def _characters(text):
    """Swift Character offsets, mapped from Qt's UTF-16 caret positions."""
    if text.isascii() and "\r\n" not in text:
        return list(text)
    source = text.encode("utf-16-le")
    finder = QTextBoundaryFinder(QTextBoundaryFinder.BoundaryType.Grapheme, text)
    start, result = 0, []
    while (end := finder.toNextBoundary()) >= 0:
        result.append(source[start * 2:end * 2].decode("utf-16-le"))
        start = end
    return result


def split_secondary(text, share):
    chars = _characters(text or "")
    if len(chars) < 2:
        return text or "", ""
    target = int(len(chars) * share + .5)
    breaks = [i for i in range(1, len(chars)) if chars[i] == " " or chars[i-1] in ",.;:!?，。；：！？、"]
    cut = min(breaks, key=lambda i: abs(i - target)) if breaks else clamp(target, 1, len(chars) - 1)
    return "".join(chars[:cut]).strip(), "".join(chars[cut:]).strip()


def split_time(cue, chars, at, words):
    """AgentBridgeServer.splitTime: inter-word silence, token fraction, or text share."""
    start, end = cue["start"], finish(cue)
    by_share = start + cue["duration"] * at / len(chars)
    if end - start <= .3:
        return clamp(by_share, start + .1, end - .1)
    before = sum(char[0].isalnum() for char in chars[:at])
    seen, previous, time = 0, None, by_share
    for word in words:
        begin = float(word.get("start", start))
        stop = float(word.get("end", begin))
        if stop <= start - .05 or begin >= end + .05:
            continue
        length = sum(char[0].isalnum() for char in _characters(word.get("text", "")))
        if length and seen + length > before:
            time = begin
            if seen < before:
                time += (stop - begin) * (before - seen) / length
            elif previous is not None and begin - previous > .08:
                time = previous + (begin - previous) * .6
            break
        seen += length
        previous = stop
    return clamp(time, start + .15, end - .15)


def split_at(doc, cue, offset, words=()):
    chars = _characters(cue.get("text", ""))
    if not 0 < offset < len(chars) or doc.locked(cue) or cue["duration"] < .2:
        return None
    head, tail = "".join(chars[:offset]).strip(), "".join(chars[offset:]).strip()
    if not head or not tail:
        return None
    point = split_time(cue, chars, offset, words or cue.get("word_times") or ())
    first, last = split_secondary(cue.get("second"), offset / len(chars))
    with doc.edit("拆分字幕"):
        second = deepcopy(cue)
        second.update(id=uid(), start=point, text=tail, second=last, duration=finish(cue) - point)
        cue.update(text=head, second=first, duration=point - cue["start"])
        if timing := cue.get("word_times"):
            cue["word_times"] = [w for w in timing if w.get("start", 0) < point]
            second["word_times"] = [w for w in timing if w.get("start", 0) >= point]
        doc.data["effects"].append(second)
        doc.choose(second)
    return second


@lru_cache(maxsize=1)
def _families():
    catalog = QCollator()
    catalog.setNumericMode(True)
    names = (name for name in QFontDatabase.families() if not name.startswith((".", "@")))
    return tuple(sorted(names, key=cmp_to_key(catalog.compare)))


class _FamilyList(QListWidget):
    def __init__(self):
        super().__init__()
        from .asset_chrome import States
        self.hot = States(self, "micro")
        self.press_row = None

    def mouseMoveEvent(self, event):
        index = self.indexAt(event.position().toPoint())
        self.hot.select(index.row() if index.isValid() else None)
        super().mouseMoveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            index = self.indexAt(event.position().toPoint())
            self.press_row = index.row() if index.isValid() else None
            self.hot.select(self.press_row)
            self.viewport().update()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        self.press_row = None
        self.viewport().update()
        super().mouseReleaseEvent(event)

    def leaveEvent(self, event):
        self.hot.select(None)
        super().leaveEvent(event)

    def hideEvent(self, event):
        self.hot.clear()
        self.press_row = None
        super().hideEvent(event)


class _FamilyDelegate(QStyledItemDelegate):
    """FontFamilyPicker uses one active family independent of hover and focus."""

    def sizeHint(self, option, index):
        return QSize(1, 28)

    def paint(self, p, option, index):
        view = self.parent()
        p.save()
        rect = QRectF(option.rect)
        checked = index.data(Qt.ItemDataRole.DecorationRole) is not None
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        wash = QColor(ink.title)
        opacity = .07 if checked else .07 * clamp(view.hot.value(index.row()), 0., 1.)
        if opacity:
            wash.setAlphaF(opacity)
            p.fillPath(continuous(rect, 6), wash)
        if view.press_row == index.row() == view.hot.active:
            wash.setAlphaF(.12)
            p.fillPath(continuous(rect, 6), wash)
        text = index.data(Qt.ItemDataRole.DisplayRole)
        family = index.data(Qt.ItemDataRole.UserRole)
        label = rect.adjusted(8, 0, -8, 0)
        p.setPen(QColor(ink.title))
        if checked:
            glyph(p, "checkmark", QRectF(label.right() - 10, label.center().y() - 5, 10, 10), ink.title)
            label.adjust(0, 0, -14, 0)
        if family:
            face = QFont(family)
            face.setPixelSize(13)
            p.setFont(face)
            title = p.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, int(label.width()))
            p.drawText(label, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, title)
        else:
            draw_line(p, label, text, 13, 400)
        p.restore()


class FamilyMenu(QWidget):
    """FontFamilyPicker, using the families installed on this system."""
    def __init__(self, anchor, current, select, *, mixed=False, default="系统默认", edge="trailing"):
        super().__init__()
        self.default = default
        self.setFixedSize(260, 360)
        self.setAccessibleName(tr("字体"))
        self.current = None if mixed else current
        self.select = select
        body = col(self)
        header = row(margin=10, gap=6)
        glass = QLabel()
        glass.setFixedWidth(10)
        glass.setAlignment(Qt.AlignmentFlag.AlignCenter)
        glass.setPixmap(icon("magnifyingglass", 11, ink.secondary).pixmap(11, 11))
        header.addWidget(glass)
        self.search = search = QLineEdit()
        search.setFixedHeight(15)
        search.setAccessibleName(tr("搜索字体"))
        search.setPlaceholderText(tr("搜索字体"))
        search.setStyleSheet("QLineEdit,QLineEdit:focus{border:0;background:transparent;"
                             "min-height:0;padding:0;font-size:12px;}")
        palette = search.palette()
        palette.setColor(QPalette.ColorRole.PlaceholderText, QColor(ink.mark) if ink.dark else QColor(0, 0, 0, 72))
        search.setPalette(palette)
        header.addWidget(search, 1)
        body.addLayout(header)
        body.addWidget(line())
        self.families = names = _FamilyList()
        names.setUniformItemSizes(True)
        names.setItemDelegate(_FamilyDelegate(names))
        names.setIconSize(QSize(10, 10))
        names.setMouseTracking(True)
        names.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        names.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        names.setStyleSheet("QListWidget{background:transparent;padding:4px;border:none;}"
                            "QListWidget::item{padding:0;border:none;}")
        names.verticalScrollBar().setStyleSheet(
            "QScrollBar:vertical{width:15px;background:transparent;margin:3px;}"
            f"QScrollBar::handle:vertical{{background:{'#646464' if ink.dark else '#BDBDBD'};"
            "border-radius:4px;min-height:18px;}"
            "QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical{height:0;}"
            "QScrollBar::add-page:vertical,QScrollBar::sub-page:vertical{background:transparent;}")
        body.addWidget(names, 1)
        names.itemClicked.connect(self.choose)
        names.itemActivated.connect(self.choose)
        search.textChanged.connect(self.filter_rows)
        search.returnPressed.connect(self.pick_result)
        self.popup = EditorPopover(anchor, self, edge=edge, pinned=edge == "trailing").popup()
        search.setFocus()
        QTimer.singleShot(0, self, self.populate)

    def populate(self):
        names = self.families
        names.setUpdatesEnabled(False)
        for family in ("", *_families()):
            item = QListWidgetItem(family or tr(self.default), names)
            item.setData(Qt.ItemDataRole.UserRole, family)
            if family == self.current:
                item.setIcon(icon("checkmark", 10, ink.title))
                item.setSelected(True)
        self.filter_rows(self.search.text())
        names.setUpdatesEnabled(True)

    def filter_rows(self, text):
        query = text.casefold()
        self.families.hot.clear()
        self.families.press_row = None
        for i in range(1, self.families.count()):
            item = self.families.item(i)
            item.setHidden(query not in item.text().casefold())
        self.families.scrollToTop()

    def pick_result(self):
        for i in range(int(bool(self.search.text())), self.families.count()):
            item = self.families.item(i)
            if not item.isHidden():
                self.choose(item)
                return

    def choose(self, item):
        if self.popup.isVisible():
            self.popup.close()
            self.select(item.data(Qt.ItemDataRole.UserRole))


def _well():
    return ink.raised if ink.dark else "#EEEEEE"


def _font_name(values):
    return values.get("font") or tr({
        "rounded": "系统圆体", "serif": "系统衬线", "mono": "系统等宽"
    }.get(values.get("font_design"), "系统默认"))


def _signature(values, key):
    if key in ("color", "box_color", "outline_color"):
        return (values.get(key) or "").upper()
    if key == "font":
        return values.get(key) or "", values.get("font_design") if not values.get(key) else None
    if key == "font_design" and values.get("font"):
        return None
    value = values.get(key)
    return round(value, 8) if isinstance(value, float) else value


def _differs(left, right):
    return any(_signature(left, k) != _signature(right, k) for k in TEXT_KEYS)


def _quiet(widget):
    widget.setStyleSheet(
        f"QAbstractButton{{padding:0;color:{ink.title};background:{_well()};border-radius:8px;"
        "font-weight:500;font-size:12px;}"
    )
    return widget

class CaptionStyle(QWidget):
    """SubtitleStyleControls. None means the timeline, an empty set means no cues."""
    _segments = Inspector._segments
    check = Inspector.check
    changed = Signal(str)

    def __init__(self, doc, ids=None, *, active=None):
        super().__init__()
        self.doc = doc
        self.active = active
        self.ids = None if ids is None else frozenset(ids)
        self.inputs = {}
        self.group_buttons = []
        self.parameter_labels = []
        self.form = col(self, (0, 0, 0, 8 if self.ids is None else 0), 8)
        common = CAPTION_STYLE | doc.data.get("caption_style", {})
        selected = [common | item for item in self.targets()] if self.ids is not None else [common]
        self.values = (selected or [common])[0].copy()
        self.mixed = {key for key in TEXT_KEYS
                      if any(_signature(v, key) != _signature(self.values, key) for v in selected)}
        self.setEnabled(bool(selected) and "subtitle" not in doc.data["locks"])
        if not selected:
            selected = [common]
        header = row(gap=6)
        self.family = _quiet(button("", self.choose_font))
        self.family.setFixedHeight(28)
        self.family.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.family.setToolTip(tr("字体"))
        holder = row(self.family, (8, 0, 8, 0), 4)
        self.name = label("—" if "font" in self.mixed else _font_name(self.values))
        self.name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.name.setStyleSheet("font-size:12px;font-weight:500;")
        self.family.setAccessibleName(self.name.text())
        holder.addWidget(self.name, 1)
        arrow = QLabel()
        arrow.setPixmap(icon("chevronDown", 9, ink.secondary).pixmap(9, 9))
        holder.addWidget(arrow)
        for child in (self.name, arrow):
            child.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        install(self.family,"toolbarWide")
        header.addWidget(self.family, 1)
        self.inputs["font"] = self.family
        bold = button("B")
        bold.setFixedSize(28, 28)
        bold.setAccessibleName(tr("粗体"))
        bold.setToolTip(tr("粗体"))
        bold.setCheckable(True)
        bold.setChecked(all(v.get("bold") for v in selected))
        bold.setStyleSheet(
            f"QPushButton{{padding:0;color:{ink.title};background:{_well()};"
            "font-size:13px;font-weight:700;border-radius:8px;}"
            f"QPushButton:checked{{background:{'#20262B' if ink.dark else '#E5ECF7'};color:{ink.title}}}"
        )
        self.bold_mixed = QFrame(bold)
        self.bold_mixed.setGeometry(10, 23, 8, 2)
        self.bold_mixed.setStyleSheet(f"background:{ink.secondary};border-radius:1px;")
        self.bold_mixed.setVisible("bold" in self.mixed)
        install(bold,"toolbar")
        bold.toggled.connect(lambda on: self._write("bold", on))
        header.addWidget(bold)
        self.inputs["bold"] = bold
        self.form.addLayout(header)
        self.color_input()
        self.percent("字号", "size", 2, 9, 100 / 1080)
        self.percent("底框", "box", 0, 100)
        self.percent("离底部", "y", 2, 60)
        animation = None if "animation" in self.mixed else self.values.get("animation", "none")
        group = self._segments({"none": "无", "fade": "淡入", "rise": "上浮", "pop": "弹出", "typewriter": "打字"},
                               animation, lambda value: self._write("animation", value))
        group.setFixedHeight(30)
        self.inputs["animation"] = group
        for btn in self.group_buttons[-1].buttons():
            btn.setFixedHeight(26)
            btn.setStyleSheet(f"QPushButton#segment{{padding:0;font-size:12px;font-weight:500;color:{ink.secondary}}}"
                              f"QPushButton#segment:checked{{color:{ink.title};font-weight:600}}")
        self.values["second_visible"] = all(v.get("second_visible", True) for v in selected)
        self.check("显示第二语言" + ("  —" if "second_visible" in self.mixed else ""), "second_visible", True)
        self.secondary_label = self.form.itemAt(self.form.count() - 1).layout().itemAt(0).widget()
        self.secondary_label.setMinimumWidth(0)
        self.secondary_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.reset_button = button("恢复全片字幕样式", self.reset)
        reset_width = _run(tr("恢复全片字幕样式"), 12, 500)[-1]
        self.reset_button.setFixedSize(*measured("恢复全片字幕样式", round(reset_width)+20, 28, role="AXButton"))
        install(self.reset_button,"ghost")
        self.form.addWidget(self.reset_button, 0, Qt.AlignmentFlag.AlignLeft)
        self.reset_button.setVisible(self.ids is not None and any(_differs(v, common) for v in selected))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        width = event.size().width()
        normal = 88 if ink.language == "en" else 64
        compact = width < 181
        self.color_layout.setSpacing(5 if compact else 10)
        self.color_content.setSpacing(3 if compact else 7)
        self.color_content.setContentsMargins(*( (2, 0, 2, 0) if compact else (5, 0, 9, 0) ))
        self.hex.setCursorPosition(0)
        for item in self.parameter_labels:
            item.setFixedWidth(max(48, min(normal, width - 93)))
            item.setStyleSheet("font-size:11px;" if compact and ink.language == "en" else "font-size:13px;")
            item.setWordWrap(ink.language == "en" and compact)
        self.secondary_label.setStyleSheet("font-size:11px;" if compact and ink.language == "en" else "font-size:13px;")
        self.secondary_label.setWordWrap(ink.language == "en" and compact)
        for btn in self.group_buttons[-1].buttons():
            space = max(1, (width - 8) // 5 - 2)
            btn.setText(btn.fontMetrics().elidedText(btn.toolTip(), Qt.TextElideMode.ElideRight, space))

    def targets(self):
        return [e for e in self.doc.data["effects"] if e["type"] == "subtitle"
                and (self.ids is None or e["id"] in self.ids)]

    def choose_font(self):
        def chosen(name):
            self.name.setText(name or tr("系统默认"))
            self.family.setAccessibleName(self.name.text())
            self._write("font", name)
        self.chooser = FamilyMenu(self.family, self.values.get("font") or "", chosen, mixed="font" in self.mixed)

    def color_input(self):
        self.color_layout = layout = row(gap=10)
        title = parameter_label("文字颜色")
        self.parameter_labels.append(title)
        title.setStyleSheet("font-size:13px;")
        layout.addWidget(title)
        well = QFrame()
        well.setFixedHeight(30)
        background = "#1F1F1F" if ink.dark else "#F2F2F2"
        well.setStyleSheet(f"QFrame{{background:{background};border:0;border-radius:7px;}}")
        self.color_content = content = row(well, (5, 0, 9, 0), 7)
        self.swatch = button("", self.choose_color)
        self.swatch.setObjectName("subtitleSwatch")
        self.swatch.setFixedSize(22, 28)
        self.swatch.setAccessibleName(tr("选择%@").replace("%@", tr("文字颜色")))
        self.swatch.setToolTip(tr("打开%@取色器").replace("%@", tr("文字颜色")))
        content.addWidget(self.swatch)
        self.hex = QLineEdit()
        self.hex.setFixedHeight(16)
        self.hex.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.hex.setStyleSheet("QLineEdit,QLineEdit:focus{background:transparent;border:none;"
                               "min-height:0;padding:0;font-size:13px;}")
        self.hex.setAccessibleName(tr("%@十六进制值").replace("%@", tr("文字颜色")))
        self.hex.setPlaceholderText("—")
        self.hex.editingFinished.connect(self.commit_hex)
        self.hex.textEdited.connect(self.preview_hex)
        self._color_gesture = False
        content.addWidget(self.hex, 1)
        layout.addWidget(well, 1)
        self.inputs["color"] = self.swatch
        self.show_color()
        self.form.addLayout(layout)

    def show_color(self):
        value = self.values.get("color", "#FFFFFF").upper()
        self.swatch.setStyleSheet(f"QPushButton#subtitleSwatch{{margin:6px 3px;padding:0;background:{value};"
                                  f"border:1px solid {ink.divider};border-radius:5px}}")
        if not self.hex.hasFocus():
            self.hex.setText("" if "color" in self.mixed else value)
            self.hex.setCursorPosition(0)

    def choose_color(self):
        self.commit_hex()
        self.palette = color_popover(self.swatch, "文字颜色", self.values["color"],
                                     lambda value: self._write("color", value),
                                     doc=self.doc, action="更改字幕颜色")

    def preview_hex(self, text):
        if not self._color_gesture and self.doc._gesture is None:
            self.doc.begin("更改字幕颜色")
            self._color_gesture = True
        if value := parse_hex(text):
            self._write("color", value)

    def commit_hex(self):
        if self._color_gesture:
            self._color_gesture = False
            self.doc.commit()
        self.hex.setText("" if "color" in self.mixed else self.values["color"].upper())

    def percent(self, text, key, lo, hi, scale=100.):
        # Keep the underlying value continuous even though the readout is
        # rounded to whole percent. The font range spans only seven percent.
        def shown(raw):
            return clamp((1 - raw if key == "y" else raw) * scale, lo, hi)

        def write(value):
            self._write(key, 1 - value / scale if key == "y" else value / scale)

        controls = row(gap=10)
        name = parameter_label(text)
        self.parameter_labels.append(name)
        name.setStyleSheet("font-size:13px;")
        controls.addWidget(name)
        current, default = shown(self.values[key]), shown(CAPTION_STYLE[key])
        bar = ParameterSlider(lo * 1000, hi * 1000, round(current * 1000), round(default * 1000), 0)
        bar.setSingleStep(100)
        bar.setPageStep(1000)
        bar.setAccessibleName(tr(text))
        bar.setToolTip(tr("双击恢复默认值"))
        bar.setFixedHeight(28)
        bar.setMinimumWidth(20)
        bar.bind(self.doc,text)
        edit = ValueBox()
        edit.setButtonSymbols(ValueBox.ButtonSymbols.NoButtons)
        edit.setRange(lo, hi)
        edit.setDecimals(0)
        edit.setSuffix("%")
        edit.setValue(current)
        edit.setAccessibleName(tr("编辑") + tr(text))
        edit.setFixedSize(45 if current >= 99.5 else 44, 26)
        edit.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        edit.setKeyboardTracking(False)
        edit.setStyleSheet(f"padding:0 6px;border:none;border-radius:6px;font-size:12px;"
                           f"background:{'#1F1F1F' if ink.dark else ink.page};")
        def readout():
            mixed = key in self.mixed
            bar.setProperty("mixed",mixed)
            text = "—" if mixed else edit.textFromValue(edit.value())+"%"
            edit.setAccessibleDescription(tr("多个值") if mixed else text)
            with QSignalBlocker(edit):
                edit.lineEdit().setText(text)

        def from_slider(n):
            with QSignalBlocker(edit):
                edit.setValue(n / 1000.)
                edit.lineEdit().setText(edit.textFromValue(edit.value()) + "%")
            write(n / 1000.)
            readout()

        def from_edit(n):
            with QSignalBlocker(bar):
                bar.setValue(round(n * 1000))
            write(n)
            readout()

        from .mixed_readout import MixedReadout
        def rollback(mixed):
            common = CAPTION_STYLE | self.doc.data.get("caption_style",{})
            targets = self.targets() if self.ids is not None else []
            self.values[key] = (common | (targets[0] if targets else {}))[key]
            if mixed:
                self.mixed.add(key)
            self.reset_button.setVisible(any(_differs(common | cue, common) for cue in targets))
        edit.readout = MixedReadout(bar,edit,readout,lambda:from_slider(bar.default),
                                    doc=self.doc,title=text,preview=from_edit,rollback=rollback)
        readout()

        bar.parameterChanged.connect(from_slider)
        edit.valueChanged.connect(from_edit)
        controls.addWidget(bar, 1)
        controls.addSpacing(8)
        controls.addWidget(edit)
        edit.bind_surface(bar,text,controls)
        self.inputs[key] = bar
        self.form.addLayout(controls)

    def _write(self, key, value, refresh=False):
        if self.active and not self.active():
            return
        if "subtitle" in self.doc.data["locks"] or self.ids == frozenset():
            return
        if key not in self.mixed and value == self.values.get(key):
            if key != "font" or value or self.values.get("font_design") == "system":
                return
        self.mixed.discard(key)
        patch = {key: value}
        if key == "font" and not value:
            patch["font_design"] = "system"
        self.values.update(patch)
        targets = self.targets()
        with self.doc.edit("更新字幕", ("subtitle", key, self.ids) if key in {"box", "size", "y"} else None):
            if self.ids is None:
                self.doc.data.setdefault("caption_style", {}).update(patch)
            for cue in targets:
                cue.update(patch)
        if key == "color":
            self.show_color()
        if key == "bold":
            self.bold_mixed.hide()
        if self.ids is not None:
            common = CAPTION_STYLE | self.doc.data.get("caption_style", {})
            self.reset_button.setVisible(any(_differs(common | cue, common) for cue in targets))
        self.changed.emit(key)

    def reset(self):
        if self.active and not self.active():
            return
        if not self.ids or "subtitle" in self.doc.data["locks"]:
            return
        common = CAPTION_STYLE | self.doc.data.get("caption_style", {})
        with self.doc.edit("恢复全片字幕样式"):
            for cue in self.targets():
                for key in TEXT_KEYS:
                    if key in common:
                        cue[key] = common[key]
                    else:
                        cue.pop(key, None)
        self.changed.emit("reset")


def cue_controls(ui):
    """EditorSubtitleInspector: text, optional translation, then style."""
    item = ui.item
    ui.page_form.setSpacing(16)
    ui.page_form.setContentsMargins(16, 4, 16, 18)
    ui.section("")
    ui.form.setContentsMargins(0, 0, 0, 1)

    def add_field(title, key):
        doc=ui.doc
        def commit(value):
            # View disappearance may happen after the new selection was
            # installed. Apply only to the original live cue, never its neighbor.
            if doc.lookup(item["id"]) is not item or doc.locked(item):
                return False
            with doc.edit(tr("编辑字幕")):
                item[key]=value
            ui.titleEdited.emit()
            return True
        stack=col(gap=4)
        lab=LineLabel(title,12,500,ink.secondary)
        lab.setFixedHeight(15)
        stack.addWidget(lab)
        field=CommittingTextField(title,item.get(key) or "",commit)
        stack.addWidget(field)
        ui.form.addLayout(stack)
        ui.inputs[key]=field

    add_field("文字", "text")
    if item.get("second_visible", ui.doc.data.get("caption_style", {}).get("second_visible", True)):
        add_field("第二语言", "second")
    hint = _CueTime(clock(item["start"]) + " – " + clock(finish(item)), interval=True)
    hint.setFixedHeight(14)
    ui.form.addWidget(hint)
    ui.section("本条字幕的样式", "subtitle")
    ui.form.setContentsMargins(0, 0, 0, 1)
    selected = [v["id"] for v in ui.doc.selected() if v.get("type") == "subtitle"]
    style = CaptionStyle(ui.doc, selected)
    ui.form.addWidget(style)
    ui.inputs.update(style.inputs)

    def modified(key):
        if key in ("second_visible", "reset"):
            QTimer.singleShot(0, style, lambda: ui.refresh(True))
        else:
            ui.adjust_form()

    style.changed.connect(modified)
    ui.remove_button("删除字幕")

class LineField(QPlainTextEdit):
    """A wrapping field with an editable draft and a grapheme-aware Return key."""
    focus = Signal()
    split = Signal(int)
    editingFinished = Signal()

    def __init__(self):
        super().__init__()
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setMinimumWidth(1)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.setTabChangesFocus(True)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.setStyleSheet("QPlainTextEdit,QPlainTextEdit:focus{border:none;background:transparent;"
                           "min-height:0;font-size:14px;padding:0;}")
        self.document().setDocumentMargin(0.)
        self.setFixedHeight(18)
        self.document().documentLayout().documentSizeChanged.connect(self.fit_text)
        self.setCenterOnScroll(False)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if event.size().width() != event.oldSize().width():
            QTimer.singleShot(0, self, self.fit_text)

    def fit_text(self):
        lines = max(1, round(self.document().size().height()))
        height = 18 if lines <= 1 else max(18, self.fontMetrics().lineSpacing() + 1) * lines
        if self.height() != height:
            self.setFixedHeight(height)
        self.verticalScrollBar().setValue(0)

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self.focus.emit()

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self.editingFinished.emit()

    def mousePressEvent(self, event):
        super().mousePressEvent(event)
        if event.button() == Qt.MouseButton.LeftButton:
            # A click in the already focused line still moves the playhead
            # when it has travelled outside the cue since focus was acquired.
            self.focus.emit()

    def keyPressEvent(self, event):
        if event.key() not in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            return super().keyPressEvent(event)
        if not (self.isReadOnly() or event.modifiers() & (Qt.KeyboardModifier.ShiftModifier |
                                                         Qt.KeyboardModifier.AltModifier)):
            pos = self.textCursor().selectionStart()
            text = self.toPlainText()
            boundary = QTextBoundaryFinder(QTextBoundaryFinder.BoundaryType.Grapheme, text)
            boundary.setPosition(pos)
            if not boundary.isAtBoundary():
                pos = boundary.toNextBoundary()
            prefix = text.encode("utf-16-le")[:pos * 2].decode("utf-16-le")
            if prefix and prefix != text:
                self.split.emit(len(_characters(prefix)))
        self.clearFocus()
        event.accept()

    def wheelEvent(self, event):
        event.ignore()


class CueRow(QFrame):
    def __init__(self, entry, ui):
        super().__init__()
        self.ui = ui
        self.key = entry["id"]
        self.selected = False
        self.typing = False
        self.setMouseTracking(True)
        self.setObjectName("cue")
        self.contact=Motion(self,"contact",lambda _:self.update())
        r = row(self, (10, 9, 10, 9), 12)
        self.timestamp = _CueTime()
        self.timestamp.setFixedSize(64, 18)
        self.timestamp.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        r.addWidget(self.timestamp, 0, Qt.AlignmentFlag.AlignTop)
        self.field = LineField()
        self.field.focus.connect(self.select)
        self.field.textChanged.connect(self.edit)
        self.field.editingFinished.connect(self.commit)
        self.field.split.connect(self.split)
        r.addWidget(self.field, 1)
        self.refresh(entry)

    def enterEvent(self,event):
        super().enterEvent(event)
        self.contact.play()

    def leaveEvent(self,event):
        super().leaveEvent(event)
        self.contact.play(0.)

    def paintEvent(self,event):
        opacity=1. if self.selected else min(1.,max(0.,self.contact.current))*.55
        if opacity<=0:
            return
        rgba=data()["colors"]["dark" if ink.dark else "light"]["controlWell"]
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setOpacity(opacity)
            painter.fillPath(continuous(QRectF(self.rect()),8),QColor.fromRgbF(*rgba))

    def refresh(self, entry):
        self.timestamp.setText(clock(entry["start"]))
        if self.typing and self.ui.doc._gesture is None:
            # A document undo or a page change can finish the interaction
            # before the platform sends its focus-out notification.
            self.typing = False
        if not self.typing and self.field.toPlainText() != entry["text"]:
            with QSignalBlocker(self.field):
                self.field.setPlainText(entry["text"])
                self.field.moveCursor(QTextCursor.MoveOperation.Start)
        self.field.setReadOnly(self.ui.doc.locked(entry))
        selected = self.ui.doc.selection == [entry["id"]]
        if self.selected != selected:
            self.selected = selected
            self.setProperty("selected", selected)
            self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.select()

    def select(self):
        doc = self.ui.doc
        cue = doc.lookup(self.key)
        if not cue:
            return
        editor = self.ui.window()
        if doc.selection != [self.key]:
            doc.choose(cue)
            editor.changed_selection()
        if not cue["start"] <= doc.position < finish(cue):
            editor.monitor.pause()
            editor.monitor.seek(cue["start"] + min(.01, cue["duration"] / 2))
            editor.timeline.ensure_visible()

    def edit(self):
        doc = self.ui.doc
        cue = doc.lookup(self.key)
        text = self.field.toPlainText()
        if not cue or doc.locked(cue) or cue["text"] == text:
            return
        if not self.typing:
            doc.begin("编辑字幕")
            self.typing = True
        with doc.edit("编辑字幕"):
            cue["text"] = text
        inspector = self.ui.window().inspector
        if inspector.item is cue and "text" in inspector.inputs:
            inspector.inputs["text"].sync(text)

    def commit(self):
        if self.typing:
            self.typing = False
            self.ui.doc.commit()

    def split(self, at):
        doc = self.ui.doc
        cue = doc.lookup(self.key)
        if not cue or doc.locked(cue):
            return
        editor = self.ui.window()
        words = ()
        if not cue.get("word_times"):
            from speech.analysis import cached_words
            words = cached_words(project_for_render(doc.data), editor.cache_dir, cue["start"], finish(cue))
        following = split_at(doc, cue, at, words)
        self.commit()
        if following:
            editor.changed_selection()


class CueList(QWidget):
    """LazyVStack: keep full edit widgets only for the visible rows and neighbors."""
    WINDOW = 64

    def __init__(self, ui):
        super().__init__()
        self.ui = ui
        self.rows = {}
        self.entries = []
        self.heights = {}
        self.offsets = []
        self.keys = []
        self.busy = False
        self.column = col(self, gap=2)
        self.column.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.deferred = QTimer(self, singleShot=True, interval=0)
        self.deferred.timeout.connect(self.mount)

    def bind(self, scroll):
        scroll.verticalScrollBar().valueChanged.connect(self.remeasure)
        scroll.viewport().installEventFilter(self)

    def remeasure(self):
        if len(self.entries) > self.WINDOW and not self.deferred.isActive():
            self.deferred.start()

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Resize:
            if isinstance(watched, CueRow):
                self.heights[watched.key] = watched.height() + 2
            elif event.size().width() != event.oldSize().width():
                self.heights.clear()
            self.remeasure()
        return super().eventFilter(watched, event)

    def count(self):
        return len(self.entries)

    def sync(self, entries):
        self.entries = entries
        keys = [item["id"] for item in entries]
        if self.keys != keys:
            self.keys = keys
            self.heights = {k: self.heights[k] for k in keys if k in self.heights}
        self.setVisible(bool(entries))
        self.mount()
        current = CAPTION_STYLE | self.ui.doc.data.get("caption_style", {})
        if _differs(current, self.ui.style_control.values):
            _style_panel(self.ui)
        self.ui.style_control.setEnabled("subtitle" not in self.ui.doc.data["locks"])

    def visible_rows(self):
        if len(self.entries) <= self.WINDOW:
            self.column.setContentsMargins(0, 0, 0, 0)
            return self.entries
        # Unseen lines are initially one row high. After layout, preserve
        # measured wrapped heights to keep the scrollbar extent accurate.
        start = 0
        self.offsets = []
        for key in self.keys:
            self.offsets.append(start)
            start += self.heights.get(key, 38)
        view = self.ui.caption_scroll.viewport()
        top = self.mapFrom(view, QPoint()).y()
        padding = max(190, view.height() // 2)
        first = min(len(self.offsets) - 1, max(0, bisect_right(self.offsets, top-padding) - 1))
        last = max(first + 1, bisect_right(self.offsets, top+view.height()+padding))
        bottom = start - self.offsets[last] if last < len(self.offsets) else 0
        self.column.setContentsMargins(0, self.offsets[first], 0, bottom)
        return self.entries[first:last]

    def mount(self):
        if self.busy:
            self.deferred.start()
            return
        self.busy = True
        try:
            visible = self.visible_rows()
            if list(self.rows) != [cue["id"] for cue in visible]:
                old = self.rows
                self.rows = {}
                for i, cue in enumerate(visible):
                    key = cue["id"]
                    item = old.pop(key, None)
                    if item is None:
                        item = CueRow(cue, self.ui)
                        item.installEventFilter(self)
                    current = self.column.itemAt(i)
                    if current is None or current.widget() is not item:
                        self.column.insertWidget(i, item)
                    self.rows[key] = item
                for item in old.values():
                    item.removeEventFilter(self)
                    item.commit()
                    self.column.removeWidget(item)
                    item.hide()
                    item.deleteLater()
            for cue in visible:
                self.rows[cue["id"]].refresh(cue)
        finally:
            self.busy = False

    def focus_cue(self, key):
        if key not in self.rows and key in self.keys:
            view = self.ui.caption_scroll
            top = self.mapTo(view.widget(), QPoint()).y()
            view.verticalScrollBar().setValue(top + self.offsets[self.keys.index(key)])
            self.mount()
        if key in self.rows:
            # Newly inserted widgets are still hidden at (0, 0) until Qt
            # processes its next layout request. Scrolling to that position
            # would recycle the target row before it receives focus. Lay out
            # just the current virtual window, including the rows above it.
            for item in self.rows.values():
                if item.isHidden():
                    item.show()
            self.column.activate()
            self.rows[key].layout().activate()
            field = self.rows[key].field
            field.setFocus()
            field.moveCursor(QTextCursor.MoveOperation.Start)
            self.ui.caption_scroll.ensureWidgetVisible(field)

    def finish(self):
        self.deferred.stop()
        for item in tuple(self.rows.values()):
            item.commit()


def _style_panel(ui):
    old = getattr(ui, "style_control", None)
    style = CaptionStyle(ui.doc)
    if old is not None:
        ui.style_column.removeWidget(old)
        old.hide()
        old.deleteLater()
    ui.style_control = style
    ui.style_column.addWidget(style)

    def sync_inspector(key):
        inspector = ui.window().inspector
        if inspector.page == "effect" and inspector.item and inspector.item.get("type") == "subtitle":
            inspector.refresh(True)

    style.changed.connect(sync_inspector)


def caption_actions(ui):
    any_cues = ui.cues.count() > 0
    invoke = ui.action.emit
    return EditorActionMenu("更多字幕操作", [
        ("用 AI 生成字幕", lambda: invoke("assistant"), "sparkles"),
        ("整理字幕", (lambda: invoke("subtitle_tidy")) if any_cues else None,
         "wand.and.stars", False, "整理文字，保留字幕时间"),
        ("对齐语音", (lambda: invoke("subtitle_align")) if any_cues else None,
         "waveform", False, "微调字幕两端的短暂静音"),
        None,
        ("导入 SRT…", lambda: invoke("srt_in"), "square.and.arrow.down"),
        ("导出 SRT…", (lambda: invoke("srt_out")) if any_cues else None, "square.and.arrow.up"),
    ])


def build_captions(ui):
    from .disclosure_body import DisclosureBody
    inset = data()["gaps"]["expandedButton"]
    content = panel()
    content.setMinimumWidth(1)
    layout = col(content, (12-inset, 12, 12-inset, 10), 12)
    layout.setAlignment(Qt.AlignmentFlag.AlignTop)
    actions = row(margin=(inset,0,inset,0),gap=6)
    ui.caption_add = add = _quiet(button("在播放头添加", lambda: ui.action.emit("subtitle"), "plus", size=12))
    install(add,"quiet")
    add.setFixedHeight(28)
    add.setMinimumWidth(5)
    add.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
    actions.addWidget(add, 1)
    ui.caption_more = more = _quiet(tool("ellipsis", "更多字幕操作", size=30, glyph_size=16))
    install(more,"toolbar")
    more.clicked.connect(lambda: caption_actions(ui).show_at(more, pinned=True))
    actions.addWidget(more)
    layout.addLayout(actions)
    key = "editor.subtitles.styleExpanded"
    # CaptionStyle already supplies the original bottom 8 pt for the shelf.
    ui.style_disclosure = disclosure = DisclosureBody("全部字幕的样式",
        ui.host.settings.value(key,False,type=bool), lambda opened:ui.host.settings.setValue(key,opened),bottom=0)
    ui.style_header = disclosure.header
    ui.style_column = disclosure.column
    ui.style_control = None
    _style_panel(ui)
    layout.addWidget(disclosure)
    entries = col(margin=(inset,0,inset,0),gap=12)
    ui.empty = panel()
    place = col(ui.empty, (0, 28, 0, 28), 6)
    for text, role in (("还没有字幕", "muted"), ("在播放头添加，或用 AI 从语音生成", "hint")):
        child = label(text, role)
        if role == "muted":
            child.setStyleSheet("font-size:13px;font-weight:500;")
        child.setAlignment(Qt.AlignmentFlag.AlignCenter)
        child.setWordWrap(True)
        place.addWidget(child)
    entries.addWidget(ui.empty)
    ui.cues = CueList(ui)
    entries.addWidget(ui.cues)
    layout.addLayout(entries)
    layout.addStretch()
    ui.caption_scroll = scroll(content)
    ui.caption_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    ui.cues.bind(ui.caption_scroll)
    ui.body.addWidget(ui.caption_scroll, 1)
    ui.sync_cues()
