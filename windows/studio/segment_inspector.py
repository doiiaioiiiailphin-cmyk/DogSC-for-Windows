"""PrimarySegmentInspector and EditorClipCanvasTools from DogSC v0.4.3."""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path

from PySide6.QtCore import Qt, QEvent, QRectF, QTimer
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (QApplication, QLabel, QToolTip, QWidget, QSizePolicy,
                               QGraphicsDropShadowEffect, QGraphicsOpacityEffect)

from engine.drawing import shaped
from engine.style import DEFAULT_STYLE
from . import measurements
from .crop_scope import _same_recording, _record
from .document import finish, frame_time
from .segmented import Segments
from .inspector_tabs import change
from .editor_tools import ToolRow
from .measured_text import LineLabel, draw_line
from .theme import ink, icon, glyph, label, button, tool, tr, col, row, font
from .timeline_menu import junction


def inserted(clip):
    # Document.freeze keeps a non-destructive frame reference until persistence.
    return bool(clip.get("inserted_id") or clip.get("inserted_image") or
                clip.get("html_path") or not clip.get("speed", 1.) or not clip.get("path"))


def has_frame(clip):
    return not inserted(clip) or bool(clip.get("inserted_image") or clip.get("uses_frame_style"))


def supports(clip, page):
    if page in ("canvas", "mockup"):
        return has_frame(clip)
    if page == "cursor":
        return not inserted(clip) and bool(clip.get("pointer"))
    if page == "camera":
        return not inserted(clip) and bool(clip.get("camera"))
    return page in ("motion", "screenEffects")


def visual_style(clip):
    # SegmentSceneStyle owns static canvas/camera/pointer/motion. The clip's
    # audio overrides and each recording's crop have a separate lifetime.
    from .scene_store import MIX, PROGRAM
    protected = MIX | PROGRAM | {"camera_crop"}
    result = {k:v for k,v in clip.get("style", {}).items() if k not in protected and not k.startswith("opening")}
    if inserted(clip) and not has_frame(clip):
        from formats.project import FLAT
        result = {k:v for k,v in result.items() if k not in FLAT or v != FLAT[k]}
        result.update(clip.get("frame_overrides",{}))
    return result


def scene_command(doc, clip, mode):
    """EditorSegmentSceneEditing: clearSceneStyle and spreadSceneStyle."""
    from copy import deepcopy
    from formats.project import FLAT
    if doc.locked(clip) or clip not in doc.data["clips"]:
        return False
    if mode != "inherit" and inserted(clip):
        return False
    titles = {"inherit":"恢复片段外观继承", "recording":"应用此段外观到整份录制", "programme":"应用此段外观到全片"}
    scene = visual_style(clip)
    selected = clip.get("scene_id")
    with doc.edit(titles[mode]):
        if mode == "programme":
            doc.data["style"].update(deepcopy(scene))
            if selected:
                doc.data["scene_id"] = selected
            else:
                doc.data.pop("scene_id", None)
        for item in doc.data["clips"]:
            if mode == "inherit":
                if item is not clip:
                    continue
            elif inserted(item) or (mode == "recording" and not _same_recording(clip, item)):
                continue
            for k in visual_style(item):
                item["style"].pop(k, None)
            item.pop("scene_id", None)
            item.pop("frame_overrides", None)
            if mode == "recording":
                item["style"].update(deepcopy(scene))
                if selected:
                    item["scene_id"] = selected
            elif inserted(item) and not has_frame(item):
                item["style"].update(FLAT)
    return True


class SceneScopeButton(ToolRow):
    """EditorInspectorScopeControls' label and chevron share one foreground."""
    def __init__(self, parent, ui):
        from .button_surfaces import install
        super().__init__(parent, tr("片段外观"), lambda: appearance_menu(ui, self))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setProperty("glyphName", "chevronDown")
        install(self, "toolbarWide", radius=measurements.token("EditorInterfaceRadius", "control"))

    def sync(self, clip):
        self.overridden = bool(visual_style(clip))
        status = tr("已自定义此素材的外观" if inserted(clip) else
                    "已覆盖此段的画面外观" if self.overridden else "继承全片画面外观")
        self.setAccessibleDescription(status)
        self.setToolTip(status + " · " + tr("调整仅作用于这一段"))
        self.parentWidget().setToolTip(self.toolTip())
        self.setText(tr("独立外观" if self.overridden else "继承全片"))
        measurements.fit(self, "editor.scene.scope", self.fontMetrics().horizontalAdvance(self.text()) + 27, 26)
        self.update()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Down and not event.modifiers():
            self.click()
            event.accept()
        else:
            super().keyPressEvent(event)

    def paintEvent(self, event):
        tone = ink.focus if self.overridden else ink.body
        with QPainter(self) as p:
            if not self.isEnabled():
                p.setOpacity(.48)
            p.setPen(QColor(tone))
            # 6 pt inset on both sides, 5 pt gap, 10 pt AppLineIcon.
            draw_line(p, QRectF(6, 0, self.width()-27, self.height()), self.text(),
                      11.5, 500, Qt.AlignHCenter, minimum_scale=.85)
            glyph(p, "chevronDown", QRectF(self.width()-16, (self.height()-10)/2, 10, 10), tone)


class _ScopeHeader(QWidget):
    def eventFilter(self, target, event):
        if event.type() != QEvent.ToolTip:
            return False
        # AppKit clamps this tag to the screen edge. Qt flips it to the
        # other side of the pointer, over the segment number and timestamp.
        pos = event.globalPos()
        QToolTip.showText(pos, self.toolTip(), self, self.rect(), self.toolTipDuration())
        screen = QApplication.screenAt(pos)
        if screen:
            area = screen.availableGeometry()
            for tag in QApplication.topLevelWidgets():
                if (isinstance(tag, QLabel) and tag.windowType() == Qt.ToolTip
                        and tag.isVisible() and tag.text() == self.toolTip()):
                    if pos.x() + tag.width() > area.right():
                        tag.move(max(area.left(), area.right() - tag.width()), tag.y())
                    break
        return True


def scope_header(ui, clip, *, inset=0, badge_text=None):
    """One scope context for the overview, the clip canvas and detail pages."""
    header = _ScopeHeader()
    header.installEventFilter(header)
    top = row(header, (inset, 0, inset, 0), 5)
    if badge_text:
        badge = LineLabel(badge_text, 11.5, 600, ink.focus, Qt.AlignHCenter)
        badge.setFixedSize(badge.sizeHint().width() + 14, 24)
        badge.setStyleSheet(f"background:{ink.selection};border-radius:7px;")
        badge.setAttribute(Qt.WA_StyledBackground)
        top.addWidget(badge)
        top.addSpacing(3)
    times = LineLabel(_span(clip), 11.5, 500, ink.secondary)
    times.setMinimumWidth(0)
    top.addWidget(times, 1)
    if inserted(clip) and not visual_style(clip):
        note = LineLabel("素材默认外观", 11.5, 500, ink.secondary)
        header.setToolTip(tr("使用插入素材的默认外观") + " · " + tr("调整仅作用于这一段"))
        top.addWidget(note)
    else:
        ui.scope_button = SceneScopeButton(header, ui)
        ui.scope_button.installEventFilter(header)
        ui.scope_button.sync(clip)
        top.addWidget(ui.scope_button)
    return header


def appearance_menu(ui, anchor):
    from .editor_tools import EditorActionMenu
    current = ui.item
    clips = [c for c in ui.doc.data["clips"] if not inserted(c)]
    related = [c for c in clips if _same_recording(current, c)]

    def send(mode):
        if current is ui.item and scene_command(ui.doc, current, mode):
            ui.refresh(True)

    choices = ["调整仅作用于这一段"]
    if visual_style(current):
        choices.append(("恢复默认外观" if inserted(current) else "恢复继承", lambda:send("inherit"), "arrow.counterclockwise"))
    if len(clips)>1 and not inserted(current):
        choices.extend([None, "把这一段的外观应用到"])
        if 1<len(related)<len(clips):
            title = tr("这份录制 · %lld 段").replace("%lld",str(len(related)))
            choices.append((title, lambda:send("recording"), "", False, "只改变同一录制中的片段"))
        title = tr("全片 · %lld 段").replace("%lld", str(len(clips)))
        choices.append((title, lambda:send("programme"), "", False, "覆盖录制片段的独立外观，可撤销"))
        choices.append("裁切和声音不随这个操作改变。")
    return EditorActionMenu("片段外观",choices).show_at(anchor,edge="bottom",pinned=True)


def stamp(t):
    """EditorInspectorView.segmentTimestamp truncates rather than rounding."""
    total = max(0, int(t * 100))
    return f"{total // 6000}:{total // 100 % 60:02d}.{total % 100:02d}"


def _span(c):
    return f"{stamp(c['start'])} – {stamp(finish(c))}"


def _name(c):
    if c.get("inserted_name"):
        return c["inserted_name"]
    if not c.get("path"):
        return tr("黑场")
    if not c.get("speed", 1):
        return tr("定格")
    return c.get("html_name") or Path(c["path"]).stem


def _header(ui, clip, index):
    ui.title.setText(tr("第 %lld 段").replace("%lld", str(index + 1)))
    if not hasattr(ui, "segment_tabs"):
        def switch(canvas):
            if ui.clip_canvas != canvas:
                ui.clip_offsets[ui.clip_canvas] = ui.viewport.verticalScrollBar().value()
                reset = not ui.expanded_sections.isdisjoint({"clip_info", "clip_actions"})
                ui.expanded_sections.difference_update({"clip_info", "clip_actions"})
                with change(ui, ui.segment_tabs):
                    ui.clip_canvas = canvas
                    if reset or not ui.switch_clip_pane or not ui.switch_clip_pane(canvas):
                        ui.refresh()
                    else:
                        ui.adjust_form()
                QTimer.singleShot(0, ui, lambda:ui.viewport.verticalScrollBar().setValue(ui.clip_offsets[canvas])
                                  if ui.page=="clip" and ui.clip_canvas == canvas else None)

        ui.clip_offsets = {False:0, True:0}
        tabs = ui.segment_tabs = Segments(((False, "片段", ""), (True, "画布", "")), ui.clip_canvas, switch)
        key = "editor.inspector.clipPanes"
        width, height = measurements.measured(key, 53, 26)
        tabs.setFixedSize(2*width+6, height+4)
        for b in tabs.buttons.values():
            measurements.identify(b,key)
        ui.header_layout.insertWidget(ui.header_layout.indexOf(ui.collapse_slot), tabs)
        ui.segment_subtitle = label("", "muted")
        ui.segment_subtitle.setParent(ui.header_bar)
        ui.segment_subtitle.setStyleSheet("font-size:12px;")
    tabs = ui.segment_tabs
    ui.collapse_slot.setFixedSize(ui.collapse_button.width()+1, ui.collapse_button.height()+4)
    ui.collapse_button.move(1,0)
    tabs.buttons[ui.clip_canvas].setChecked(True)
    tabs.show()
    ui.inputs["clip_panes"] = tabs
    subtitle = inserted(clip)
    ui.header_bar.setFixedHeight(71 if subtitle else 53)
    ui.header_layout.setContentsMargins(10, 1, 11, 18 if subtitle else 0)
    if subtitle:
        sub = ui.segment_subtitle
        sub.setGeometry(16, 45, max(1, ui.width() - 32), 15)
        sub.setText(sub.fontMetrics().elidedText(_name(clip), Qt.TextElideMode.ElideRight, sub.width()))
        sub.show()


def _tone(name, amount):
    color = QColor(name)
    color.setAlphaF(amount)
    return color


def _chrome(amount):
    return _tone("#FFFFFF" if ink.dark else "#000000", amount)


def marks(clips, selected, total, width):
    """EditorInspectorArtwork.EditorSegmentMap.marks. Coalesce only hairline spans."""
    spans, focused, run = [], None, None
    if total <= 0 or width <= 0:
        return spans, focused
    scale = width / total
    for i, clip in enumerate(clips):
        left, w = clip["start"] * scale, clip["duration"] * scale
        if i == selected:
            length = min(width, max(w - 2, 4.))
            focused = QRectF(min(width-length, max(0., left+(w-length)/2)), 3, length, 12)
        if w < 5:
            if run is None:
                run = left
        else:
            if run is not None and left > run:
                spans.append(QRectF(run, 5.5, left-run, 7))
            run = None
            if i != selected:
                spans.append(QRectF(left+1, 5.5, w-2, 7))
    if run is not None and width > run:
        spans.append(QRectF(run, 5.5, width-run, 7))
    return spans, focused


class _Raised(QWidget):
    def __init__(self, parent):
        super().__init__(parent)
        shadow = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(6.)
        shadow.setOffset(0, 0)
        shadow.setColor(_tone(ink.action, .35))
        self.setGraphicsEffect(shadow)

    def paintEvent(self, event):
        if self.parentWidget().focused:
            with QPainter(self) as p:
                p.setRenderHint(QPainter.RenderHint.Antialiasing)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(ink.action))
                p.drawRoundedRect(self.parentWidget().focused, 6, 6)


class SegmentMap(QWidget):
    def __init__(self, clips, selected, total):
        super().__init__()
        self.setFixedHeight(18)
        self.clips, self.selected, self.total = clips, selected, total
        self.spans, self.focused = [], None
        self.raised = _Raised(self)

    def resizeEvent(self, event):
        self.spans, self.focused = marks(self.clips, self.selected, self.total, self.width())
        self.raised.setGeometry(self.rect())
        self.raised.update()

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(_chrome(.06))
            p.drawRoundedRect(QRectF(0, 2, self.width(), 14), 7, 7)
            p.setBrush(_chrome(.17))
            for rect in self.spans:
                p.drawRoundedRect(rect, 3.5, 3.5)


class _Poster(QWidget):
    def __init__(self, samples, path):
        super().__init__()
        self.setFixedSize(54, 34)
        self.samples, self.path = samples, path
        if samples:
            samples.ready.connect(self.update)

    def paintEvent(self, event):
        if self.samples is None:
            return
        image = self.samples.get(self.path, 0., 160, 100)
        if image is None or image.isNull():
            return
        with QPainter(self) as p:
            p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
            p.setClipPath(shaped(QRectF(0, 0, 54, 33.75), 6))
            scale = max(54 / image.width(), 33.75 / image.height())
            w, h = scale*image.width(), scale*image.height()
            p.drawImage(QRectF((54-w)/2., (33.75-h)/2., w, h), image)


def _source(ui, clip):
    from .media import probe
    from .storage import PRIMARY
    data, path = ui.doc.data, clip["path"]
    source = _record(data, clip) or {}
    secondary = source.get("id", PRIMARY) != PRIMARY
    name = (source.get("name") or Path(path).stem) if secondary else tr("本项目录制")
    try:
        info = probe(path)
    except (OSError, ValueError, RuntimeError):
        info = data
    duration = int(source.get("source_duration") or clip.get("source_duration") or info["duration"])
    desc = f"{info['width']} × {info['height']} · {duration // 60}:{duration % 60:02}"

    def reveal():
        editor = ui.window()
        if getattr(editor, "library", None):
            editor.library.reveal_recording(path)

    card = button("", reveal)
    card.setAccessibleName(name + "、" + desc)
    card.setStyleSheet(f"QPushButton{{background:{ink.control};padding:0;border-radius:9px;}}"
                       f"QPushButton:hover{{background:{ink.cardHover}}}"
                       f"QPushButton:pressed{{background:{ink.cardPressed}}}")
    card.setFixedHeight(50)
    layout = row(card, (10, 8, 10, 8), 10)
    layout.addWidget(_Poster(getattr(ui.window(), "samples", None), path))
    text = col(gap=2)
    title = row(gap=5)
    if secondary:
        color = (ink.action, ink.secondary, ink.title)[(source.get("color_index") or 0) % 3]
        swatch = QLabel()
        swatch.setFixedSize(8, 8)
        swatch.setStyleSheet(f"background:{color};border-radius:3px;")
        title.addWidget(swatch)
    caption = label("")
    caption.setStyleSheet("font-size:13px;font-weight:500")
    caption.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    caption.resizeEvent = lambda e:caption.setText(caption.fontMetrics().elidedText(name, Qt.TextElideMode.ElideRight, caption.width()))
    title.addWidget(caption, 1)
    text.addLayout(title)
    meta = label(desc)
    meta.setFont(font(12, mono=True))
    meta.setStyleSheet(f"font-size:12px;color:{ink.mark};")
    text.addWidget(meta)
    layout.addLayout(text, 1)
    arrow = QLabel()
    arrow.setPixmap(icon("chevron", 15, ink.mark).pixmap(15, 15))
    layout.addWidget(arrow)
    ui.inputs["clip_source"] = card
    return card


def _section(ui, title, symbol, detail=None):
    ui.section(title, symbol, detail)
    group = ui.form.parentWidget().parentWidget().layout()
    # The original section's hit target extends 6pt beyond the usual inset.
    head = group.takeAt(0).widget()
    head.layout().setContentsMargins(6, 0, 6, 0)
    head.setStyleSheet("padding:0;")
    pad = measurements.data()["gaps"]["disclosure"]
    holder = row(margin=(pad+4, 0, pad+4, 0))
    holder.addWidget(head)
    group.insertLayout(0, holder)
    group.itemAt(group.count()-1).layout().setContentsMargins(pad+10, 0, pad+10, 0)
    ui.form.setContentsMargins(0, 0, 0, 1)
    return ui.form


def _inset(form, amount=10, gap=8):
    block = col(margin=(amount, 0, amount, 0), gap=gap)
    form.addLayout(block)
    return block


def _disclosure(ui, key, title):
    expanded = key in ui.expanded_sections

    def toggle():
        ui.expanded_sections.symmetric_difference_update({key})
        ui.refresh(True)

    trigger = button("", toggle)
    trigger.setAccessibleName(tr(title))
    trigger.setAccessibleDescription(tr("已展开" if expanded else "已折叠"))
    trigger.setFixedHeight(measurements.measured(title, None, 44,role="AXButton")[1])
    trigger.setStyleSheet("QPushButton{background:transparent;border:none;padding:0;border-radius:9px;}"
                          "QPushButton:hover{background:rgba(128,128,128,18);}")
    head = row(trigger, (10, 0, 10, 0), 10)
    caption = label(title)
    caption.setStyleSheet("font-size:14px;font-weight:500;")
    head.addWidget(caption, 1)
    chevron = QLabel()
    chevron.setFixedWidth(20)
    chevron.setAlignment(Qt.AlignmentFlag.AlignCenter)
    chevron.setPixmap(icon("chevronDown" if expanded else "chevron", 12, ink.secondary).pixmap(12, 12))
    head.addWidget(chevron)
    ui.inputs[key] = trigger
    folded = col()
    folded.addWidget(trigger)
    ui.form.addLayout(folded)
    if expanded:
        inner = col(margin=(10, 4, 10, 8), gap=8)
        folded.addLayout(inner)
        return inner


def _readout(form, title, text, glyph=None):
    line = row(gap=8)
    if glyph:
        symbol = QLabel()
        symbol.setFixedSize(14, 14)
        symbol.setPixmap(icon(glyph, 13, ink.mark).pixmap(13, 13))
        line.addWidget(symbol)
    for i, value in enumerate((title, text)):
        item = label(value)
        color = ink.secondary if i == 0 else (ink.title if glyph else ink.mark)
        item.setStyleSheet(f"font-size:11px;color:{color};")
        item.setFixedHeight(14 if glyph else 22)
        line.addWidget(item, int(i == 0))
    form.addLayout(line)


def _information(ui, clip, index):
    count = len(ui.doc.data["clips"])
    rate = clip.get("speed") or clip.get("native_rate") or 1.
    _section(ui, "片段信息", "film", f"{rate:g}×")
    block = _inset(ui.form)
    times = row(gap=8)
    for v, flex in ((_span(clip), 1), (tr("共 %lld 段").replace("%lld", str(count)), 0)):
        field = label(v, "muted")
        field.setStyleSheet("font-size:12px;")
        field.setFixedHeight(15)
        times.addWidget(field, flex)
    block.addLayout(times)
    if clip.get("crop_override"):
        from .crop_controls import segment_actions
        section = ui.form
        ui.form = block
        segment_actions(ui, clip)
        ui.form = section
    if not inserted(clip):
        block.addWidget(_source(ui, clip))
    if count > 1:
        block.addWidget(SegmentMap(ui.doc.data["clips"], index, ui.doc.duration))
    info = _disclosure(ui, "clip_info", "详情")
    if info is not None:
        start = clip.get("in", 0.) if clip.get("speed") else clip.get("native_in", 0.)
        _readout(info, "输出时长", stamp(clip["duration"]), "clock")
        _readout(info, "输出区间", _span(clip), "rectangle.inset.filled")
        _readout(info, "源区间", f"{stamp(start)} – {stamp(start+clip['duration']*rate)}", "film.stack")
        if not inserted(clip):
            for title, flag in (("麦克风", "microphone"), ("摄像头", "camera")):
                _readout(info, title, "已录制" if clip.get(flag) else "未录制")



def associated(data, clip):
    """ProjectTimeline.associatedEffectAudioClips on the output clock."""
    threshold = max(15., 3.*clip["duration"])
    for e in data["effects"]:
        if e.get("type") != "audio" or e.get("video_origin"):
            continue
        overlap = min(finish(e), finish(clip)) - max(e["start"], clip["start"])
        if overlap > .02 and (e.get("audio_kind", e.get("kind")) == "effect" or e["duration"] <= threshold):
            yield e


def _mixer(ui, clip, title, stem, name, default, *, effect=None):
    mark = "microphone" if name == "mic" else "speaker"
    prefix = (name + "_") if name else ""
    key, flag = prefix+"volume", prefix+"muted"
    target = effect if effect is not None else clip["style"]
    muted = bool(target.get(flag, ui.values.get(flag, False)))
    level = float(target.get(key, default))

    def store(field, value):
        with ui.doc.edit("调整片段音量" if field == key else "切换片段静音", (stem, field, clip["id"])):
            target[field] = value

    def mute():
        store(flag, not muted)
        QTimer.singleShot(0, ui, lambda:ui.refresh(True))

    tail = tool("speakerOff" if muted else mark, "取消静音" if muted else "静音", mute, 26, 15,
                ink.action if muted else ink.mark, check=True)
    tail.setChecked(not muted)
    tail.setAccessibleName(tr("%@启用").replace("%@", tr(title)))
    tail.setObjectName(stem+".enabled")
    measurements.fit(tail,stem+".enabled",26,26)
    name = tr("%@音量").replace("%@", tr(title))
    ui.slider(name, key, 0, 100, default, suffix="%", mult=100, fn=lambda v:store(key, v),
              value=level, caption=title, tail=tail, muted=muted)
    if effect is not None:
        ui.inputs[stem+".volume"] = ui.inputs.pop(key)
    else:
        ui.inputs[flag] = tail


def _sound(ui, clip):
    media = inserted(clip)
    # ProjectTimeline.InsertedMedia.hasEmbeddedAudio exposes controls for
    # any ordinary movie (including the silent solid-color insert).
    embedded = bool(clip.get("path") and clip.get("speed",1.) and not clip.get("inserted_image")
                    and not clip.get("is_freeze") and not clip.get("overlay_tail")
                    and (clip.get("soundtrack") or not (clip.get("html_path") or clip.get("source_html"))))
    others = list(associated(ui.doc.data, clip)) if media else []
    mic, system = bool(clip.get("microphone")), bool(clip.get("system_audio") or clip.get("has_audio"))
    if not (embedded or others if media else system or mic):
        return
    section = _section(ui, "声音", "speaker")
    ui.form = _inset(section, gap=4 if media else 8)
    if media:
        if clip.get("audio_group"):
            ui.form.addWidget(label("声音已分离到音频轨", "muted"))
        elif embedded:
            _mixer(ui, clip, "音效音量" if clip.get("html_path") else "音量", "editor.inserted.audio", "system",
                   (clip.get("soundtrack") or {}).get("volume", 1.))
        for e in others:
            title = "音效音量" if len(others) == 1 and not embedded else Path(e["path"]).stem
            _mixer(ui, clip, title, "editor.inserted.audioClip."+str(e["id"]), "", 1., effect=e)
    else:
        style = DEFAULT_STYLE | ui.doc.data["style"]
        if system:
            _mixer(ui, clip, "系统声音", "editor.recording.source.system", "system", style["system_volume"])
        if mic:
            _mixer(ui, clip, "麦克风", "editor.recording.source.microphone", "mic", style["mic_volume"])
    ui.end_section()
    ui.form.addSpacing(14)


def _crop(ui, clip):
    from .crop_controls import _quiet, _width
    from .storage import PRIMARY

    def start():
        monitor = getattr(ui.window(), "monitor", None)
        if monitor:
            monitor.start_crop(clip.get("source_id") or PRIMARY)
        else:
            ui.action.emit("crop")

    form = _inset(_section(ui, "裁切", "crop"))
    title = "裁切画面…"
    b = button(title, start, "crop")
    b.setFixedSize(*measurements.measured(title,100 if ink.language=="zh" else _width(tr(title),12)+40,28,role="AXButton"))
    b.setStyleSheet(_quiet(inside_tile=True))
    form.addWidget(b, 0, Qt.AlignmentFlag.AlignLeft)
    ui.inputs["clip_crop"] = b
    count = sum(_same_recording(clip, other) for other in ui.doc.data["clips"] if not inserted(other))
    note = label("这份录制在主轨上出现多次，裁切时可以选择只裁这一段，或整份录制。"
                 if count > 1 else "这份录制只出现这一次，裁切作用于它本身。", "hint")
    note.setWordWrap(True)
    note.setMinimumWidth(0)
    if ink.language == "zh":
        note.setFixedHeight(28 if count > 1 else 14)
    form.addWidget(note)
    ui.end_section()
    ui.form.addSpacing(14)


def _action(ui, form, key, title, symbol, callback, destructive=False):
    rgb = "255,255,255" if ink.dark else "0,0,0"
    button_ = button("", callback)
    button_.setStyleSheet("QPushButton{padding:0;background:transparent;border-radius:7px;}"
                         f"QPushButton:hover{{background:rgba({rgb},15);}}"
                         f"QPushButton:pressed{{background:rgba({rgb},25);}}")
    button_.setAccessibleName(tr(title))
    layout = row(button_, (8, 6, 12, 6), 9)
    tile = QLabel()
    tile.setAlignment(Qt.AlignmentFlag.AlignCenter)
    tile.setFixedSize(24, 24)
    shade = _tone(ink.signal, .1) if destructive else _chrome(.055)
    tint = _tone(ink.signal, .86) if destructive else _tone(ink.title, .68)
    tile.setStyleSheet(f"background:{shade.name(QColor.NameFormat.HexArgb)};border-radius:12px;")
    tile.setPixmap(icon(symbol, 14, tint.name(QColor.NameFormat.HexArgb)).pixmap(14, 14))
    layout.addWidget(tile)
    caption = label(title)
    caption.setWordWrap(True)
    caption.setMinimumWidth(0)
    caption.setStyleSheet(f"font-size:13px;font-weight:500;color:{ink.signal if destructive else ink.title};")
    layout.addWidget(caption, 1)
    button_.setFixedHeight(36 if caption.fontMetrics().horizontalAdvance(caption.text()) <= 216 else 46)
    for w in (caption, tile):
        w.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    ui.inputs[key] = button_
    form.addWidget(button_)
    return button_


def sync_position(ui, t, *, force=False):
    split = ui.inputs.get("clip_split")
    if split is None:
        return
    c = ui.item
    at = frame_time(ui.doc.data, t)
    enabled = ui.doc.split_target(at,c) is not None
    if not force and enabled == split.isEnabled() and split.toolTip():
        return
    split.setEnabled(enabled)
    split.graphicsEffect().setOpacity(1. if enabled else .42)
    if enabled:
        from .shortcut_sheet import _pretty
        key = ui.settings.value("shortcuts/split", "S") if ui.settings else "S"
        split.setToolTip(tr("在播放头处分割（%@）").replace("%@", _pretty(key)))
    else:
        split.setToolTip(tr("把播放头移进这个片段内部后才能分割"))


def _editing(ui, clip, index):
    _section(ui, "剪辑", "scissors")
    details = _disclosure(ui, "clip_actions", "更多剪辑操作")
    if details is not None:
        card = QWidget()
        card.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        card.setObjectName("segmentActions")
        card.setStyleSheet(f"QWidget#segmentActions{{background:{ink.control};border-radius:9px;}}")
        stack = col(card, 4, 2)
        details.setContentsMargins(10, 4, 10, 8)
        details.addWidget(card)
        split = _action(ui, stack, "clip_split", "在播放头处分割", "scissors",
                        lambda: ui.doc.split(target=clip))
        split.setGraphicsEffect(QGraphicsOpacityEffect(split))
        sync_position(ui, ui.doc.position)
        clips = ui.doc.data["clips"]
        previous = clips[index-1] if index else None
        following = clips[index+1] if index+1 < len(clips) else None
        for before, neighbor in ((True, previous), (False, following)):
            action = junction(ui.doc, neighbor, clip) if before else junction(ui.doc, clip, neighbor)
            if not action:
                continue
            gap, run = action
            if gap > 0:
                title = ("还原之前的剪切（已剪 %@）" if neighbor else "还原开头剪切（已剪 %@）") if before else (
                         "还原之后的剪切（已剪 %@）" if neighbor else "还原结尾剪切（已剪 %@）")
                _action(ui, stack, "clip_restore_before" if before else "clip_restore_after",
                        tr(title).replace("%@", stamp(gap)), "arrow.uturn.backward", run)
            elif not before:
                _action(ui, stack, "clip_merge", "合并与下一片段", "link", run)
    ui.end_section()
    ui.form.addSpacing(18)
    _action(ui, _inset(ui.form), "clip_delete", "删除这个片段", "trash",
            lambda:ui.action.emit("delete"), destructive=True)


def _canvas_header(ui, clip):
    ui.form.addWidget(scope_header(ui, clip, inset=8))
    if clip.get("crop_override"):
        from .crop_controls import segment_actions
        segment_actions(ui, clip)
    ui.form.addSpacing(4)
    if inserted(clip) and not clip.get("inserted_image"):
        from formats.project import FLAT

        def framing(value):
            if value == has_frame(clip):
                return
            with ui.doc.edit("应用画面样式" if value else "全屏显示"):
                clip["uses_frame_style"] = value
                style = clip["style"]
                if value:
                    for k, v in FLAT.items():
                        if style.get(k) == v:
                            style.pop(k)
                    style.update(clip.pop("frame_overrides", {}))
                else:
                    frame = {k:style[k] for k in FLAT if k not in ("x", "y", "scale") and k in style}
                    if frame:
                        clip["frame_overrides"] = {
                            k:ui.values[k] for k in FLAT if k not in ("x", "y", "scale")
                        }
                    for k, v in FLAT.items():
                        if k not in ("x", "y", "scale"):
                            style[k] = v
            ui.refresh(True)

        tabs = Segments(((False, "全屏", ""), (True, "套用画面样式", "")), has_frame(clip), framing, ui)
        tabs.buttons[False].setToolTip(tr("铺满整个画面，不带背景和边框，适合开场、标题和黑场。"))
        tabs.buttons[True].setToolTip(tr("和录屏一样显示在背景上，带边距、圆角和阴影。"))
        ui.inputs["clip_framing"] = tabs
        inset = row(margin=(8, 0, 8, 0))
        inset.addWidget(tabs)
        ui.form.addLayout(inset)
    ui.form.addSpacing(9)


@contextmanager
def _block(ui, margins):
    root = ui.page_form
    widget = QWidget()
    root.addWidget(widget)
    ui.page_form = ui.form = col(widget, margins, 0)
    try:
        yield widget
    finally:
        ui.page_form = ui.form = root


def controls(ui):
    clip = ui.item
    if clip is None:
        return
    index = ui.doc.data["clips"].index(clip)
    _header(ui, clip, index)
    ui.is_style = True
    ui.global_style = False
    ui.values = DEFAULT_STYLE | ui.doc.data["style"] | clip.get("style", {})
    # Both tabs use the very same appearance rows. Only their header and
    # the clip's editing tools change. Keep them for this inspector refresh
    # so a click doesn't rebuild and polish the form during the slide.
    ui.form.setContentsMargins(0, 0, 0, 24)
    ui.form.setSpacing(0)
    common = ui.inputs
    ui.inputs = {}
    with _block(ui, (8, 13, 8, 0)) as canvas_header:
        _canvas_header(ui, clip)
    canvas_inputs, scope = ui.inputs, ui.scope_button
    ui.inputs, ui.scope_button = {}, None
    with _block(ui, (6, 4, 6, 23)) as clip_header:
        if clip.get("title_scene_id") and getattr(ui,"motion_editor",None):
            # The clip pane reserves 10px for wide row hit targets. Shared
            # title sections need the same 16px inset as the overlay inspector.
            with _block(ui, (10, 0, 10, 14)):
                ui.page_form.setSpacing(14)
                ui.motion_editor.clip_controls(ui)
        _information(ui, clip, index)
    clip_inputs = ui.inputs
    ui.inputs = common
    ui.form = _inset(ui.page_form, amount=8, gap=0)
    ui._appearance_rows(ui.values, clip)
    ui.end_section()
    ui.inputs = clip_inputs
    with _block(ui, (6, 13, 6, 0)) as tools:
        if not clip.get("title_scene_id"):
            _sound(ui, clip)
        if not inserted(clip):
            _crop(ui, clip)
        if clip.get("html_path") and not clip.get("title_scene_id") and getattr(ui, "motion_editor", None):
            ui.motion_editor.clip_controls(ui)
        _editing(ui, clip, index)
    revision = ui.doc.revision

    def switch(canvas):
        if ui.doc.revision != revision or ui.item is not clip:
            return False
        ui.inputs = common | (canvas_inputs if canvas else clip_inputs)
        ui.scope_button = scope if canvas else None
        canvas_header.setVisible(canvas)
        clip_header.setVisible(not canvas)
        tools.setVisible(not canvas)
        return True

    ui.switch_clip_pane = switch
    switch(ui.clip_canvas)
    if ui.doc.locked(clip):
        ui.content.setEnabled(False)

