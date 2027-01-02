"""Contextual inspector for screen occurrences, compositing and timeline layers."""

from __future__ import annotations

from pathlib import Path
from PySide6.QtCore import Qt, Signal, QSignalBlocker, QTimer, QRectF
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QWidgetItem, QSpacerItem,
    QWidget,
    QLabel,
    QComboBox,
    QLineEdit,
    QColorDialog,
    QFileDialog,
    QSizePolicy,
    QAbstractSpinBox,
    QFontComboBox,
    QButtonGroup,
    QAbstractButton,
)
from .theme import ink, tr, tool, button, label, panel, col, row, line, scroll, clear, icon, menu
from .parameters import ParameterSlider, ValueBox, defer_refresh, parameter_label
from .document import track, clip_at, finish, timecode, clamp
from . import measurements
from .measured_text import LineLabel
from .inspector_disclosure import Chevron,describe,reveal_overview
from .media import MEDIA_FILTER
from .timeline import TRACK_NAMES, EFFECT_NAMES, pill
from engine.style import DEFAULT_STYLE
from .inspector_cards import (ChoiceGrid,FramePreview,InspectorTile,segments,FAMILIES,
                              frame_choice,frame_defaults)

TEXTURES={"none":"无质感","crt":"CRT 显像管","vhs":"VHS 录像带","fisheye":"鱼眼","film":"胶片","macro":"RGB 微距","prism":"棱镜折射"}

PAGES = {
    "canvas": ("背景", "layers"),
    "layout": ("布局", "layout"),
    "mockup": ("样机", "display"),
    "cursor": ("光标", "cursor"),
    "screenEffects": ("画面效果", "lens"),
    "keyboard": ("按键","keyboard"),
    "camera": ("摄像头", "camera"),
    "audio": ("声音", "speaker"),
    "motion": ("运镜", "zoom"),
    "opening": ("开场", "opening"),
    "clip": ("主画面片段", "film"),
}
RATIOS = ["适应", "16:9", "4:3", "9:16", "1:1", "3:4", "2.39:1", "1:2.39", "自定义"]
TEXT_KEYS = (
    "anchor",
    "font_design",
    "size",
    "box",
    "box_color",
    "font",
    "color",
    "bold",
    "second_visible",
    "outline",
    "outline_color",
    "animation",
    "align",
    "y",
)
PALETTE = [
    "#0B182B",
    "#272B33",
    "#FCF7EF",
    "#D8D6CF",
    "#B5E0F7",
    "#4C7ACA",
    "#6249CC",
    "#FFBF5E",
    "#FC8564",
    "#ECC2DF",
]
TITLE_STYLE = dict(
    size=52.0,
    bold=True,
    box=0.0,
    color="#FFFFFF",
    box_color="#000000",
    font="",
    animation="none",
    outline=0.0,
    outline_color="#000000",
    align="center",
    y=0.5,
)
CAPTION_STYLE = dict(TITLE_STYLE, size=32.4, box=1.0, y=0.95, anchor="bottom", second_visible=True, font_design="system")
PATTERNS = {
    "obsidianGrid": "深色网格",
    "engineeringWhiteGrid": "浅色网格",
    "midnightDots": "深色点阵",
    "architecturalDots": "浅色点阵",
    "isometricMesh": "等角网格",
    "cyberDriftGrid": "流动网格",
    "starfieldDots": "流动点阵",
    "auroraFluid": "流体渐变",
}
OPENINGS = {
    "none": "无",
    "spotlight": "聚光",
    "triptych": "三联",
    "headline": "大字",
    "focusIn": "入焦",
    "rise3D": "升起",
    "orbit3D": "侧旋",
    "sideSlide": "侧滑",
    "light3D": "轻 3D",
    "converge": "聚拢",
}


class Switch(QAbstractButton):
    """SkySwitchTrack with native per-appearance, hover and pressed plates."""
    def __init__(self,value,registry=None,key=None):
        from ui_motion import SwitchFilm
        super().__init__()
        self.setCheckable(True)
        self.setChecked(value)
        self.film=SwitchFilm(self,registry,key)
        self.setFixedSize(31,18)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def enterEvent(self,event):
        super().enterEvent(event)
        self.update()

    def leaveEvent(self,event):
        super().leaveEvent(event)
        self.update()

    def paintEvent(self,event):
        image=self.film.frame(ink.dark,self.underMouse() and self.isEnabled(),self.isDown())
        with QPainter(self) as p:
            if not self.isEnabled():p.setOpacity(.48)
            p.drawImage(QRectF(-2,-2,35,22),image)


class SwitchLabel(QLabel):
    def __init__(self,text):
        super().__init__(tr(text))
        self.setProperty("role","muted")
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Preferred,QSizePolicy.Policy.Preferred)

    def mousePressEvent(self,event):
        if event.button()==Qt.MouseButton.LeftButton and self.buddy() and self.buddy().isEnabled():
            self.buddy().setDown(True)
            event.accept()
        else:super().mousePressEvent(event)

    def mouseReleaseEvent(self,event):
        if self.buddy() and self.buddy().isDown():
            self.buddy().setDown(False)
            if self.rect().contains(event.position().toPoint()):self.buddy().click()
            event.accept()
        else:super().mouseReleaseEvent(event)





class Choice(QComboBox):
    def __init__(self, *args, **kwargs):
        from ui_popups import prepare_combo
        super().__init__(*args, **kwargs)
        prepare_combo(self)

    def wheelEvent(self, ev):
        if self.hasFocus():
            super().wheelEvent(ev)
        else:
            ev.ignore()


def _inspector_hairline():
    from .editor_tools import chrome
    divider=line()
    divider.setStyleSheet(f"QFrame#hair {{background:{chrome(.10).name(QColor.NameFormat.HexArgb)};}}")
    return divider


class _FrameText(QLineEdit):
    """ScreenFrameMetadataField. A focus session previews one undoable edit."""
    def __init__(self,ui,key,title,hint):
        from .editor_tools import chrome
        super().__init__(str(ui.values[key]))
        self.ui,self.key=ui,key
        self.session=None
        window_title=key=="frame_title"
        self.action="修改窗口标题" if window_title else "修改浏览器地址"
        self.setAccessibleName(tr(title))
        self.setToolTip(tr(self.action))
        self.setPlaceholderText(tr(hint))
        self.setMaxLength(120 if window_title else 240)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed)
        argb=QColor.NameFormat.HexArgb
        stroke=QColor(ink.title)
        stroke.setAlphaF(stroke.alphaF()*.46)
        self.setStyleSheet(
            "QLineEdit,QLineEdit:focus{font-size:11px;padding:0 8px;min-height:28px;max-height:28px;"
            f"border:1px solid {chrome(.07).name(argb)};border-radius:6px;"
            f"background:{chrome(.055).name(argb)};color:{ink.title};"
            f"placeholder-text-color:{ink.mark if ink.dark else '#b4b4b4'};}}"
            f"QLineEdit:focus{{background:{chrome(.09).name(argb)};border-color:{stroke.name(argb)};}}")
        self.setFixedHeight(30)
        self.textEdited.connect(self.preview)
        self.returnPressed.connect(self.clearFocus)

    def preview(self,text):
        # Start on the first edit so a focus change alone never consumes
        # a pending slider or card command.
        doc=self.ui.doc
        if self.hasFocus() and self.session is None and doc._gesture is None:
            self.original=self.ui.values[self.key]
            doc.begin(self.action)
            self.session=doc._gesture
        self.ui._write(self.key,text)

    def finish(self,cancel=False):
        session,self.session=self.session,None
        if session is None or self.ui.doc._gesture is not session:
            return
        value=self.original if cancel else self.text().strip()
        if value!=self.text():
            self.setText(value)
            if not cancel:
                self.ui._write(self.key,value)
        self.ui.doc.commit(cancel=cancel)

    def focusOutEvent(self,event):
        self.finish()
        super().focusOutEvent(event)

    def keyPressEvent(self,event):
        if event.key()==Qt.Key.Key_Escape:
            self.finish(cancel=True)
            self.clearFocus()
            event.accept()
            return
        super().keyPressEvent(event)


class _SectionItem(QWidgetItem):
    """Apply EditorInspectorSection's negative horizontal padding to the entire button."""
    def __init__(self,widget,pad):
        super().__init__(widget)
        self.pad=pad

    def setGeometry(self,area):
        super().setGeometry(area.adjusted(-self.pad,0,self.pad,0))


class Inspector(QWidget):
    collapse = Signal()
    action = Signal(str)
    titleEdited = Signal()
    info = Signal(str)

    def __init__(self, doc, settings=None):
        super().__init__()
        self.doc = doc
        self.settings=settings
        self.sound_pickers=[]
        self.setMinimumWidth(320)
        self.setMaximumWidth(480)
        self.setObjectName("sheet")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.page = "home"
        self.global_style = True
        self.item = None
        self.inputs = {}
        self.group_buttons = []
        layout = col(self)
        self.expanded_sections = set()
        self.reveal_target=None
        self.home_segment = None
        self.home_rows = {}
        self.clip_canvas = False
        self.background_tab=None
        self.prefers_dark_frame=False
        self.stage=None
        header = self.header_layout = row(margin=(16, 1, 11, 0), gap=8)
        self.back_target=None
        self.back = tool("chevronLeft", "返回", lambda:(self.back_target or self.home)(), 26, 14)
        self.back.setObjectName("editor.settings.back")
        measurements.fit(self.back,"editor.settings.back",26,26)
        header.addWidget(self.back)
        self.parent_page=button("",lambda:(self.parent_target or self.home)())
        self.parent_page.setStyleSheet(f"padding:0;font-size:12px;font-weight:500;color:{ink.secondary}")
        header.addWidget(self.parent_page)
        self.parent_arrow=QLabel()
        self.parent_arrow.setPixmap(icon("chevron",10,ink.secondary).pixmap(10,10))
        self.parent_arrow.setFixedSize(16,26)
        self.parent_arrow.setAlignment(Qt.AlignmentFlag.AlignCenter)
        header.addWidget(self.parent_arrow)
        self.title = label("检查器", "title")
        header.addWidget(self.title, 1)
        from .lens_inspector import comparison_button
        self.compare_button=comparison_button(self)
        header.addWidget(self.compare_button)
        self.compare_gap=QSpacerItem(0,0)
        header.addItem(self.compare_gap)
        self.badge=label("")
        self.badge.setFixedHeight(23)
        self.badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.badge.setStyleSheet(f"font-size:11px;font-weight:600;background:{ink.selection};color:{ink.focus};border-radius:6px")
        header.addWidget(self.badge)
        self.collapse_button = tool("sidebarRight", "收起检查器", self.collapse.emit, 28, 16)
        measurements.fit(self.collapse_button,"editor.inspector.collapse",28,28)
        # EditorWorkspaceSurface pins collapse to y=11, irrespective of the
        # additional tab strip or subtitle on the selected-segment header.
        self.collapse_slot=QWidget()
        self.collapse_slot.setFixedSize(self.collapse_button.size())
        self.collapse_button.setParent(self.collapse_slot)
        header.addWidget(self.collapse_slot)
        self.header_bar=header_w = panel()
        header_w.setLayout(header)
        header_w.setFixedHeight(49)
        layout.addWidget(header_w)
        layout.addWidget(line())
        self.content = panel()
        self.content.setMinimumWidth(186)
        self.disclosures={}
        self.switch_plays={}
        self.page_form=self.form=col(self.content, (16, 6, 16, 18), 8)
        self.form.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.viewport = scroll(self.content)
        self.viewport.verticalScrollBar().setStyleSheet(f"""
            QScrollBar:vertical {{width:15px;background:transparent;margin:3px;}}
            QScrollBar::handle:vertical {{background:{'#646464' if ink.dark else '#BDBDBD'};border-radius:4px;min-height:23px;}}
            QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical {{height:0px;}}
            QScrollBar::add-page:vertical,QScrollBar::sub-page:vertical {{background:transparent;}}""")
        layout.addWidget(self.viewport)
        from .inspector_navigation import Navigation
        self.navigation = Navigation(self)
        self._form_revision = 0
        self.refresh()

    def home(self):
        self.page = "home"
        self.clip_canvas = False
        self.doc.choose()
        self.refresh()
        self.action.emit("selection_only")

    def show_page(self, k, *, source_row=None):
        if k=="canvas" and self.page!="canvas":
            self.background_tab=None
            self.full_wallpapers=True
        if k=="layout":
            self.expanded_sections.add("layout")
            self.page="home"
        else:self.page = k
        self.refresh(source_row=source_row)

    def selection(self):
        selected = self.doc.selected()
        if len(selected)>=2:
            self.page="group"
            self.clip_canvas=False
            self.refresh()
            return
        e = next(iter(selected), None)
        if e and track(e)=="key":
            opening=self.page!="home" or "keyboard" not in self.expanded_sections
            self.page="home"
            self.clip_canvas=False
            self.expanded_sections.add("keyboard")
            self.refresh(True)
            # appRevealWhenExpanded fires only on expansion. Selecting another
            # keystroke changes the actions row without moving the scroll view.
            if opening:QTimer.singleShot(0,self,lambda:self.reveal_group("keyboard"))
            return
        if len(selected) == 1 and track(e)=="screen" and self.back_target is not None:
            from .segment_inspector import supports
            if supports(e, self.page):
                self.refresh(True)
                return
        retain = ((self.page=="clip" and bool(e) and track(e)=="screen") or
                  (self.page=="home" and not e and "keyboard" in self.expanded_sections))
        self.page = "effect" if e and track(e) != "screen" else ("clip" if e else "home")
        if self.page!="clip":self.clip_canvas=False
        if not retain:
            self.expanded_sections.difference_update({"clip_info","clip_actions"})
        self.refresh(retain)

    def close_sounds(self):
        for picker in self.sound_pickers:
            picker.dispose()
        self.sound_pickers=[]

    def refresh(self, keep_scroll=False, *, source_row=None):
        if keep_scroll and defer_refresh(self):
            return
        old = self.navigation.scroll_position(self.page, keep_scroll)
        pending = self.navigation.begin(self.page, source_row)
        self._form_revision += 1
        revision = self._form_revision
        # QLayout queues child.show() for a visible parent. Build while hidden
        # so one show publishes every row, including the running switch film.
        self.content.hide()
        try:
            self._build_form()
        finally:
            self.content.show()
        if pending:
            self.layout().activate()
            self.navigation.settle_layout()
        self.form.activate()
        bar = self.viewport.verticalScrollBar()
        bar.setValue(old)
        self.navigation.end(pending)

        def relayout():
            if revision != self._form_revision:
                return
            self.content.setMinimumHeight(self.form.sizeHint().height())
            bar.setValue(old)
            if self.stage:
                self.stage.update()

        QTimer.singleShot(0, self, relayout)

    def _build_form(self):
        camera_page = self.page=="camera"
        if camera_page!=getattr(self,"_had_camera_page",False):
            self._had_camera_page = camera_page
            monitor = getattr(self.window(),"monitor",None)
            if monitor and hasattr(monitor,"canvas"):
                monitor.canvas.update()
        # Both are EditorDisclosure.localExpanded, owned by the cursor page.
        if self.page!="cursor":
            self.expanded_sections.difference_update(("cursor_advanced","cursor_timing"))
        self.close_sounds()
        self.parent_target=self.back_target=None
        self.parent_page.hide()
        self.parent_arrow.hide()
        self.compare_gap.changeSize(0,0)
        self.header_bar.setFixedHeight(49)
        self.compare_button.hide()
        self.compare_button.setChecked(False)
        self.header_layout.setSpacing(8)
        if hasattr(self,"group_subtitle"):self.group_subtitle.hide()
        if getattr(self,"shot_bar",None):
            self.shot_bar.hide()
            self.layout().removeWidget(self.shot_bar)
            self.shot_bar.deleteLater()
            self.shot_bar=None
        if self.page!="effect" or not any(t.get("type") in ("zoom","tilt") for t in self.doc.selected()):
            self.shot_page="framing"
        if hasattr(self,"segment_tabs"):
            self.segment_tabs.hide()
            self.segment_subtitle.hide()
            self.collapse_slot.setFixedSize(self.collapse_button.size())
            self.collapse_button.move(0,0)
        if hasattr(self,"camera_crumb"):
            self.camera_crumb.hide()
            self.header_layout.setSpacing(8)
        if hasattr(self,"video_filename"):
            self.video_filename.hide()
            self.title.parentWidget().setFixedHeight(49)
        self.stage=None
        self.scope_button=None
        self.switch_clip_pane=None
        self.badge.hide()
        self.header_layout.setContentsMargins(16 if self.page=="home" else 10,1,11,0)
        self.end_section()
        self.form.setContentsMargins(16,6,16,18)
        self.home_rows.clear()
        self.inline_groups={}
        if hasattr(self,"reveal_motion"):self.reveal_motion.stop()
        self.form.setSpacing(8)
        clear(self.form)
        self.inputs = {}
        self.group_buttons = []
        self.item = next(iter(self.doc.selected()), None)
        if self.page=="group" and len(self.doc.selected())<2:
            self.page=("clip" if track(self.item)=="screen" else "effect") if self.item else "home"
        if self.page == "effect" and (not self.item or track(self.item) == "screen"):
            self.page = "home"
        self.back.setVisible(self.page != "home")
        self.content.setEnabled(True)
        self.values = {}
        self.is_style = False
        if self.page == "home":
            self.title.setText(tr("画布"))
            self._home()
        elif self.page == "group":
            from .group_inspector import show_group
            show_group(self)
        elif self.page == "effect":
            self.values = self.item
            name = self.item["type"]
            self.title.setText(tr(EFFECT_NAMES.get(name, TRACK_NAMES[track(self.item)][0])))
            self._effect()
        else:
            self.title.setText(tr(PAGES[self.page][0]))
            if not self.item or track(self.item) != "screen":
                self.item = clip_at(self.doc.data, self.doc.position)
            if self.page == "clip":
                self.values = self.item
                self._clip()
            else:
                self.is_style = True
                effective = DEFAULT_STYLE | self.doc.data["style"]
                if self.page in ("keyboard","audio","opening"):
                    self.global_style=True
                elif self.page=="screenEffects":
                    self.global_style=not self.item or self.item["id"] not in self.doc.selection
                elif self.page in ("canvas","mockup","cursor","camera","motion"):
                    self.global_style=not self.item or (len(self.doc.data["clips"])<=1 and self.item["id"] not in self.doc.selection)
                if not self.global_style and self.item:
                    effective.update(self.item["style"])
                self.values = effective
                if self.page in ("canvas","mockup","cursor","camera","motion"):
                    if self.item and self.item["id"] in self.doc.selection:
                        self.back_target=lambda:self.show_page("clip")
                if self.page in ("canvas","mockup","cursor","camera"):
                    self._detail_header()
                getattr(self, "_" + self.page)()
        # EditorInspectorView.inspectorBack distinguishes a nested clip page.
        nested = self.back_target is not None
        identity = "editor.segment.back" if nested else "editor.settings.back"
        self.back.setObjectName(identity)
        measurements.identify(self.back,identity)
        self._back_hint()
        self.end_section()
        self.form.addStretch(1)
        self.form.invalidate()
        self.content.setMinimumHeight(self.form.sizeHint().height())
        self.content.updateGeometry()
        if self.item and self.doc.locked(self.item) and self.page not in ("home",) and not self.is_style:
            self.content.setEnabled(False)

    def _scope(self, v):
        self.global_style = v
        self.refresh()

    def _inherit(self):
        with self.doc.edit("恢复全片设置"):
            for key in self.inputs:
                self.item["style"].pop(key, None)
        self.refresh(True)

    def _write(self, key, value, refresh=False):
        if self.is_style:
            dest = [self._style_target(key)]
        else:
            dest = [self.values]
        with self.doc.edit("调节属性", (self.page, key, tuple(self.doc.selection))):
            for d in dest:
                d[key] = value
            if self.is_style:
                self.values[key] = value
        if key in ("text", "second"):
            self.titleEdited.emit()
        if self.stage:self.stage.update()
        if self.scope_button:self._update_scope()
        if key=="border" and bool(value)!=("border_color" in self.inputs):
            refresh=True
        if refresh:
            QTimer.singleShot(0, self, lambda: self.refresh(True))

    def prepare_title_sections(self):
        # Only prepare empty chrome. Bind the disclosure, text, sound and
        # property controls to the real selection when the user inserts a title.
        if getattr(self, "_preparing_sections", False):
            return
        self._preparing_sections = True
        self._title_sections = getattr(self, "_title_sections", {})
        todo = iter((("标题文字","text",""), ("音效","speaker",""),
                     ("布局","layout",None), ("外观","halfCircle",None)))

        def prepare_one():
            for text, glyph, detail in todo:
                key = text, glyph, detail is not None
                if key not in self._title_sections:
                    parts = self._section_parts(text, glyph, detail, 0)
                    parts[0].sizeHint()
                    self._title_sections[key] = parts
                    QTimer.singleShot(16, self, prepare_one)
                    return
            self._preparing_sections = False

        QTimer.singleShot(0, self, prepare_one)

    def _section_parts(self, text, glyph, detail, outset):
        group=QWidget(self.page_form.parentWidget())
        group.hide()
        pad=measurements.data()["gaps"]["disclosure"] if glyph else 0
        stack=col(group,(0,10,0,0),8)
        width_pad=max(pad,outset)
        slot=QWidget(group)
        slot.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Preferred)
        head=arrow=caption=None
        if glyph:
            head=button("")
            head.setFixedHeight(26)
            head.setAccessibleName(tr(text))
            h=row(head,margin=(pad,0,pad,0),gap=7)
            mark=QLabel()
            mark.setPixmap(icon(glyph,16,ink.title).pixmap(16,16))
            h.addWidget(mark)
            title=LineLabel(text,13,600,ink.title)
            h.addWidget(title,1)
            if detail is not None:
                caption=LineLabel(str(detail),11,500,ink.secondary)
                h.addWidget(caption)
            arrow=QLabel()
            h.addWidget(arrow)
            for child in head.findChildren(QLabel):
                child.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            # EditorInspectorSection applies editorToolbarPress to the entire label.
            from .button_surfaces import install
            head.setStyleSheet("QPushButton{background:transparent;border:0;padding:0;}")
            install(head,"toolbarWide",radius=9)
            if width_pad==pad:stack.addWidget(head)
            else:
                head.setParent(group)
                stack.addItem(_SectionItem(head,pad-width_pad))
                head.show()
        elif text:
            stack.addWidget(label(text,"section"))
        for child in (slot,_inspector_hairline()):
            gap=width_pad-(outset if child is slot else 0)
            inset=row(margin=(gap,0,gap,0))
            if child is slot:body_row=inset
            inset.addWidget(child)
            stack.addLayout(inset)
        return group,width_pad,slot,head,arrow,caption,body_row

    def section(self,text,glyph="",detail=None,*,outset=0):
        self.end_section()
        key=(self.page,self.item.get("type") if self.item else None,text)
        parts=None
        if not outset and self.item and self.item.get("title_scene_id"):
            parts=getattr(self,"_title_sections",{}).pop((text,glyph,detail is not None),None)
        if parts is None:
            parts=Inspector._section_parts(self,text,glyph,detail,outset)
        group,width_pad,slot,head,arrow,caption,body_row=parts
        # addItem(_SectionItem) skips Qt's addWidget reparenting. A prepared
        # title section belongs to the clip tab, which can be hidden or
        # destroyed independently of the inspector's outer content widget.
        parent = self.page_form.parentWidget()
        if group.parentWidget() is not parent:
            group.setParent(parent)
        if caption is not None:
            caption.setText(tr(str(detail)))
        self.page_form.addItem(_SectionItem(group,width_pad))
        group.show()
        self.form=col(slot,(outset,0,outset,2),8)
        self.form.setAlignment(Qt.AlignmentFlag.AlignTop)
        if glyph:
            from .section_disclosure import SectionDisclosure
            head.setProperty("accessibilityIdentifier","inspector.section."+text)
            head.disclosure=SectionDisclosure(self,key,head,arrow,slot,body_row)

    def adjust_form(self):
        self.page_form.invalidate()
        self.content.setMinimumHeight(self.page_form.sizeHint().height())
        self.content.updateGeometry()

    def end_section(self):
        self.form=self.page_form

    def remove_button(self,title):
        from .button_surfaces import install
        self.end_section()
        b=button(title,lambda:self.action.emit("delete"),"trash","danger",15)
        b.setFixedHeight(30)
        b.setStyleSheet("font-size:13px;font-weight:500;padding:0 11px;")
        install(b,"destructive")
        self.form.addWidget(b)
        return b

    def hint(self, text):
        w = label(text, "small")
        w.setWordWrap(True)
        self.form.addWidget(w)

    def nav(self, text, glyph, fn):
        w = button(text, fn, glyph, "", 16)
        w.setFixedHeight(32)
        w.setStyleSheet("text-align:left;padding:4px;")
        a = row(w, (0, 0, 5, 0))
        a.addStretch()
        arrow = QLabel()
        arrow.setPixmap(icon("chevron", 11).pixmap(11, 11))
        arrow.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        a.addWidget(arrow)
        self.form.addWidget(w)

    def _segments(self, options, current, fn):
        group=segments([(key,name,"") for key,name in options.items()],current,fn,self)
        self.group_buttons.append(group.group)
        self.form.addWidget(group)
        return group

    def pick(self, text, key, options, default=None, refresh=False):
        layout = row(gap=7)
        if text:
            layout.addWidget(label(text, "muted"))
        combo = Choice()
        combo.setMinimumWidth(70)
        combo.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        combo.setAccessibleName(tr(text or key))
        combo.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        for k, v in options.items():
            combo.addItem(tr(v), k)
        combo.setCurrentIndex(max(0, combo.findData(self.values.get(key, default))))
        combo.currentIndexChanged.connect(lambda i: self._write(key, combo.itemData(i), refresh))
        self.inputs[key] = combo
        layout.addWidget(combo, 1)
        self.form.addLayout(layout)

    def check(self, text, key, default=False, refresh=False, *, value=None, fn=None):
        r = row(gap=4)
        lab=SwitchLabel(text)
        _,toggle_height=measurements.measured(text,h=30,role="AXCheckBox")
        lab.setMinimumHeight(toggle_height if 26<=toggle_height<=34 else 30)
        lab.setStyleSheet("font-size:13px;")
        r.addWidget(lab,1)
        switch = Switch(bool(self.values.get(key, default)) if value is None else bool(value),
                        getattr(self,"switch_plays",None),(getattr(self,"page",None),key,
                        tuple(getattr(getattr(self,"doc",None),"selection",()))))
        switch.setAccessibleName(tr(text))
        lab.setBuddy(switch)
        switch.toggled.connect(fn or (lambda state: self._write(key, state, refresh)))
        self.inputs[key] = switch
        r.addWidget(switch)
        self.form.addLayout(r)
        return switch

    def text(self, text, key, default=""):
        stack = col(gap=4)
        if text:
            stack.addWidget(label(text, "muted"))
        field = QLineEdit(str(self.values.get(key, default)))
        field.setAccessibleName(tr(text or key))
        field.setFixedHeight(28)
        stack.addWidget(field)
        self.form.addLayout(stack)
        self.inputs[key] = field
        field.textEdited.connect(lambda v: self._write(key, v))

    def slider(
        self,
        text,
        key,
        lo,
        hi,
        default=None,
        suffix="",
        mult=1.0,
        decimals=0,
        fn=None,
        invert=False,
        value=None,
        caption=None,
        tail=None,
        muted=False,
        tail_gap=6,
    ):
        r = row(gap=10)
        name = parameter_label(caption or text)
        r.addWidget(name)
        step = 10**decimals
        initial = (
            self.values.get(key, default if default is not None else DEFAULT_STYLE.get(key, lo))
            if value is None
            else value
        )
        reset = (
            DEFAULT_STYLE.get(key, default if default is not None else initial)
            if self.is_style
            else (default if default is not None else initial)
        )

        def show(x):
            return clamp((1 - x if invert else x) * mult, lo, hi)

        def write(n):
            raw = 1 - n / mult if invert else n / mult
            if fn:
                fn(raw)
            else:
                self._write(key, raw)

        knee=0.
        if lo>=0:
            if suffix=="×":knee=step
            elif suffix.strip()=="s":knee=.5*step
            elif suffix=="px" or key in ("padding","radius","border","camera_border","frame_inner","frame_outer","background_blur","cursor_stiffness","cursor_damping"):
                knee=max((hi-lo)/8.,1.)*step
        bar = ParameterSlider(
            round(lo * step), round(hi * step), round(show(initial) * step), round(show(reset) * step),knee
        )
        bar.setAccessibleName(tr(text))
        bar.setMinimumWidth(30)
        _,measured_height=measurements.measured(text,h=28,role="AXUnknown")
        bar.setFixedHeight(measured_height if 24<=measured_height<=30 else 28)
        bar.bind(self.doc,text,self)
        with QSignalBlocker(bar):
            bar.setValue(show(initial)*step)
        edit = ValueBox()
        edit.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        edit.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        edit.setRange(lo, hi)
        edit.setDecimals(decimals)
        edit.setSuffix(suffix.strip())
        edit.setValue(show(initial))
        edit.setKeyboardTracking(False)
        edit.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight)
        edit.setAccessibleName(tr("编辑")+tr(text))

        def bar_changed(n):
            with QSignalBlocker(edit):
                edit.setValue(n / step)
            write(n / step)

        def edit_changed(n):
            with QSignalBlocker(bar):
                bar.setValue(n * step)
            write(n)

        # A second editor may share this Swift binding (for example the
        # tilt pad's Z field and its disclosure slider). Reflect that
        # transaction without starting another edit or losing precision.
        def reflect(raw):
            val=show(raw)
            with QSignalBlocker(bar),QSignalBlocker(edit):
                bar.setValue(val*step)
                edit.setValue(val)
        bar.reflect=reflect

        bar.parameterChanged.connect(bar_changed)
        edit.valueChanged.connect(edit_changed)
        r.addWidget(bar, 1)
        r.addSpacing(8)
        r.addWidget(edit)
        edit.bind_surface(bar,text,r)
        from .canvas_feedback import attach
        attach(self,text,bar,edit)
        if self.page!="group":
            edit.exact_entry(bar,self.doc,text,edit_changed,self)
        if muted:
            from PySide6.QtWidgets import QGraphicsOpacityEffect
            for control in (name,bar,edit):
                control.setEnabled(False)
                if control is name:
                    wash=QGraphicsOpacityEffect(control)
                    wash.setOpacity(.5)
                    control.setGraphicsEffect(wash)
        if tail:
            full=row(gap=tail_gap)
            full.addLayout(r,1)
            full.addWidget(tail)
            r=full
        self.inputs[key] = bar
        self.form.addLayout(r)

    def color(self, text, key, default="#FFFFFF"):
        r = row(gap=10)
        lab=label(text,"muted")
        lab.setFixedWidth(88 if ink.language=="en" else 64)
        lab.setStyleSheet("font-size:13px;")
        r.addWidget(lab)
        well=panel("group")
        well.setFixedHeight(30)
        value=row(well,(8,0,9,0),10)
        b = button("")
        b.setAccessibleName(tr(text))
        b.setFixedSize(16,16)
        edit = QLineEdit()
        edit.setFixedHeight(26)
        edit.setMinimumWidth(56)
        edit.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed)
        edit.setAlignment(Qt.AlignmentFlag.AlignLeft|Qt.AlignmentFlag.AlignVCenter)
        edit.setMaxLength(7)
        edit.setAccessibleName(tr(text))
        edit.setStyleSheet("QLineEdit,QLineEdit:focus{background:transparent;border:none;padding:0;font-size:13px;}")

        def update(color):
            color = QColor(color)
            if not color.isValid():
                color = QColor(default)
            edit.setText(color.name().upper())
            b.setStyleSheet(f"background-color:{color.name()};border:1px solid {ink.divider};border-radius:6px;")

        def commit():
            raw=edit.text().strip().lstrip("#")
            c=QColor("#"+raw)
            if c.isValid() and len(raw) in (3,6) and c!=QColor(self.values.get(key, default)):
                self._write(key,c.name())
            update(self.values.get(key,default))

        def choose():
            color = QColorDialog.getColor(QColor(self.values.get(key, default)), self, tr(text))
            if color.isValid():
                update(color.name())
                self._write(key, color.name())

        update(self.values.get(key, default))
        edit.editingFinished.connect(commit)
        b.clicked.connect(choose)
        value.addWidget(b)
        value.addWidget(edit,1)
        r.addWidget(well,1)
        self.inputs[key] = b
        self.form.addLayout(r)

    def _overview_row(self,key,detail,*,inline=False,expand=0):
        # EditorSettingsOverview.InspectorDetailRow and InspectorInlineGroup.
        title,mark=PAGES[key]
        self.home_rows[key]=row_button=button("",lambda:self._open_overview(key,inline))
        identity={"canvas":"editor.settings.background","keyboard":"editor.programme.keyboard",
                  "audio":"editor.programme.sound","opening":"editor.programme.opening"}.get(key,"editor.settings."+key)
        measurements.identify(row_button,identity)
        row_button.setFixedHeight(measurements.measured(identity,h=34)[1])
        row_button.setAccessibleName(tr(title))
        row_button.setProperty("glyphName",mark)
        row_button.setStyleSheet("QPushButton,QPushButton:checked,QPushButton:hover,QPushButton:pressed{padding:0;border:none;background:transparent;}")
        layout=row(row_button,(8,0,6,0),10)
        symbol=QLabel()
        symbol.setPixmap(icon(mark,16,ink.secondary).pixmap(16,16))
        layout.addWidget(symbol)
        open_now=inline and key in self.expanded_sections
        toggled=getattr(self,"disclosure_change",None)==key
        if inline:
            row_button.setCheckable(True)
            row_button.setChecked(open_now)
        describe(row_button,detail or "")
        title_label=LineLabel(title,13.5,500,ink.focus if open_now else ink.title)
        layout.addWidget(title_label)
        layout.addStretch()
        if key=="layout" and open_now:
            layout.setContentsMargins(8,0,5,0)
            reset=button("恢复位置与大小",self._reset_position,"undo","",12)
            measurements.fit(reset,"editor.layout.resetPlacement",112,26)
            reset.setStyleSheet("QPushButton,QPushButton:hover,QPushButton:pressed{padding:0 6px;border:none;background:transparent;font-size:12px;}")
            reset.setEnabled(any(self.values.get(k)!=DEFAULT_STYLE[k] for k in ("scale","x","y")))
            layout.addWidget(reset)
        elif detail:
            value=LineLabel(detail,12.5,400,ink.secondary,Qt.AlignmentFlag.AlignRight)
            value.setObjectName("editor.summary."+key)
            value.setMinimumWidth(0)
            value.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Preferred)
            value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            layout.addWidget(value,30)
        arrow=Chevron(row_button,open_now,overview=True,triggered=toggled)
        layout.addWidget(arrow)
        from .button_surfaces import install
        install(row_button,"toolbarWide",radius=9 if inline else 8)
        if key=="layout" and open_now:install(reset,"toolbarWide",radius=9)
        for child in row_button.findChildren(QLabel):
            child.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        if expand:
            row_button.setParent(self.form.parentWidget())
            self.form.addItem(_SectionItem(row_button,expand))
            row_button.show()
        else:self.form.addWidget(row_button)
        if open_now:
            outer=self.form
            inner=QWidget()
            self.inline_groups[key]=inner
            self.form=col(inner,(8,6,8,5),4)
            getattr(self,"_inline_"+key)()
            self.form=outer
            self.form.addWidget(inner)
            if toggled:reveal_overview(inner)
        self.form.addSpacing(1)

    def _open_overview(self,key,inline):
        if inline:
            self.expanded_sections.symmetric_difference_update({key})
            if key=="keyboard" and any(track(e)=="key" for e in self.doc.data["effects"]):
                timeline=getattr(self.window(),"timeline",None)
                if timeline:timeline.set_keys_expanded(key in self.expanded_sections)
            self.disclosure_change=key
            try:self.refresh(True)
            finally:self.disclosure_change=None
            if key in self.inline_groups:
                QTimer.singleShot(0,self,lambda:self.reveal_group(key))
        else:
            self.global_style = key in ("audio","keyboard","opening") or len(self.doc.data["clips"])<=1
            self.show_page(key, source_row=self.home_rows.get(key))

    def resizeEvent(self,event):
        super().resizeEvent(event)
        if hasattr(self,'navigation'):self.navigation.clear()
        key=getattr(self,"reveal_target",None)
        if key and key in self.expanded_sections and event.size()!=event.oldSize():
            # AppKeyboardFocusScrollRequest watches viewport size. Manual
            # scrolling is intentionally not a trigger.
            QTimer.singleShot(0,self,lambda:self.reveal_group(key) if key==self.reveal_target else None)

    def reveal_group(self,key):
        # AppKeyboardFocusScrollTarget.appRevealWhenExpanded scrolls minimally
        # to expose the requested group, including its 5pt trailing inset.
        from ui_motion import Motion
        if key not in self.inline_groups or key not in self.home_rows:return
        self.reveal_target=key
        self.form.activate()
        bar=self.viewport.verticalScrollBar()
        height=self.viewport.viewport().height()
        start=self.home_rows[key].mapTo(self.content,self.home_rows[key].rect().topLeft()).y()
        group=self.inline_groups[key]
        end=group.mapTo(self.content,group.rect().topLeft()).y()+group.height()
        target=min(start,max(bar.value(),end-height))
        if target==bar.value():return
        if not hasattr(self,"reveal_motion"):
            self.reveal_motion=Motion(self,"fade",lambda v:bar.setValue(round(v)))
            bar.sliderPressed.connect(self.reveal_motion.stop)
        self.reveal_motion.play(target,start=bar.value())

    def _reset_position(self):
        target=self.values
        with self.doc.edit("恢复位置与大小"):
            for k in ("x","y","scale"):
                self._style_target(k)[k]=target[k]=DEFAULT_STYLE[k]
        self.refresh(True)

    def _style_target(self,key):
        if self.global_style or self.page=="opening" or key.startswith(("system_","mic_","typing_","key_","opening")) or key in (
            "match_loudness","volume","click_sounds","click_sound","click_volume","motion_sounds","motion_sound","motion_volume"):
            return self.doc.data["style"]
        return self.item["style"]

    def _inline_layout(self):
        self.form.setContentsMargins(8,6,8,9)
        self.form.setSpacing(8)
        self.slider("水平","x",0,100,suffix="%",mult=100)
        self.slider("垂直","y",0,100,suffix="%",mult=100)
        self.slider("素材缩放","scale",.25,4,suffix="×",decimals=2)
        from .media_rotation import controls
        controls(self, self.item)
        if not getattr(self,"layout_framed",True):return
        self.form.addWidget(line())
        parent=self.form
        self.form=col(gap=4)
        self.slider("画布边距","padding",0,360,mult=10.8,caption="边距")
        if self.values["frame"]=="none":
            self.slider("画面圆角","radius",0,160,caption="圆角")
        else:
            self.slider("内容圆角","frame_inner",0,160,caption="圆角",default=frame_defaults(self.values["frame"])["frame_inner"])
        self.slider("外描边","border",0,40,caption="描边")
        if self.values.get("border",0)>0:
            self.color("描边颜色","border_color")
            self.slider("描边不透明度","border_opacity",0,100,default=1.,suffix="%",mult=100,caption="不透明度")
        self.slider("阴影强度","shadow",0,100,suffix="%",mult=100,caption="阴影")
        parent.addLayout(self.form)
        self.form=parent

    def _inline_keyboard(self):
        self._keyboard()

    def _audio_summary(self):
        clips=self.doc.data["clips"]
        v=self.values
        audio=[]
        if any(i.get("has_audio") or i.get("system_audio") for i in clips):
            audio.append(tr("系统静音") if v.get("system_muted") else f"{round(v['system_volume']*100)}%")
        if any(i.get("microphone") for i in clips):
            audio.append(tr("麦克风静音") if v.get("mic_muted") else f"{round(v['mic_volume']*100)}%")
        if v.get("match_loudness"):audio.append("−16 LUFS")
        return " · ".join(audio) or tr("音效与响度")

    def _inline_audio(self):
        from .sound_picker import Picker,TITLES,has_clicks
        clips=self.doc.data["clips"]
        self.form.setSpacing(4)
        def separator():
            self.form.addSpacing(5)
            self.form.addWidget(line())
            self.form.addSpacing(5)
        def mixer(prefix,title,mark,channel):
            key=prefix+"_volume"
            flag=prefix+"_muted"
            muted=bool(self.values[flag])
            def adjust(value):
                self._write(key,value)
                self.update_summary("audio",self._audio_summary())
            def mute():
                self._write(flag,not muted,True)
            tail=tool("speakerOff" if muted else mark,"取消静音" if muted else "静音",mute,26,15,
                      ink.action if muted else ink.mark)
            tail.setAccessibleName(tr("%@启用").replace("%@",tr(title)))
            tail.setObjectName("editor.audio."+channel+".enabled")
            self.inputs[flag]=tail
            self.slider(tr("%@音量").replace("%@",tr(title)),key,0,100,suffix="%",mult=100,
                        fn=adjust,caption=title,tail=tail,muted=muted)
        system=any(c.get("has_audio") or c.get("system_audio") for c in clips)
        microphone=any(c.get("microphone") for c in clips)
        if system:mixer("system","系统声音","speaker","system")
        if microphone:mixer("mic","麦克风","microphone","microphone")
        if system or microphone:separator()
        for name in TITLES:
            self.sound_pickers.append(Picker(self,name,Switch))
            if name=="click" and self.values.get("click_sounds") and not has_clicks(clips):
                note=self._parameter_note("当前剪辑没有点击记录，可试听音色或存为场景预设。")
                note.setObjectName("editor.audio.clicksUnavailable")
            if name=="typing" and self.values.get("typing_sounds") and not any(
                    e.get("activity")=="typing" for e in self.doc.data["effects"]):
                note=self._parameter_note("当前剪辑没有打字记录，可试听音色或存为场景预设。")
                note.setObjectName("editor.audio.typingUnavailable")
        separator()
        self.check("统一导出响度","match_loudness",refresh=True).setObjectName("editor.audio.matchLoudness")
        if self.values.get("match_loudness"):
            self._parameter_note("按整段混音调整至约 −16 LUFS，保留峰值余量。")

    def _inline_opening(self):
        from .opening_inspector import build
        build(self,True)

    @staticmethod
    def _span(c):
        def stamp(t):
            text=timecode(t)
            return text[1:] if text.startswith("0") and len(text.split(":"))==2 else text
        return stamp(c["start"])+" – "+stamp(finish(c))

    def _update_scope(self):
        self.scope_button.sync(self.item)

    def _detail_header(self):
        self.form.setSpacing(0)
        c=self.item
        scoped=not self.global_style and bool(c)
        self.form.setContentsMargins(16,8 if scoped else 16,16,18)
        if scoped:
            title=tr("画面")+" · "+(f"第 {self.doc.data['clips'].index(c)+1} 段" if ink.language=="zh" else f"Clip {self.doc.data['clips'].index(c)+1}")
            self.badge.setText(title)
            self.badge.setFixedWidth(max(89,self.badge.fontMetrics().horizontalAdvance(title)+14))
            self.badge.show()
            from .segment_inspector import scope_header
            self.form.addWidget(scope_header(self,c))
            self.form.addSpacing(20)
        if self.page in ("canvas","mockup"):
            self.stage=FramePreview(self,PATTERNS)
            self.form.addWidget(self.stage)
            self.form.addSpacing(26)

    def _home(self):
        data=self.doc.data
        c=self.item=clip_at(data,self.doc.position)
        self.home_segment=c.get("id") if c else None
        self.form.setContentsMargins(8,13,8,23)
        self.form.setSpacing(0)
        self.is_style=True
        self.global_style=len(data["clips"])<=1
        self.values=v=DEFAULT_STYLE | data["style"] | (c["style"] if c else {})
        if c and not self.global_style:
            from .segment_inspector import scope_header
            n=data["clips"].index(c)+1
            title=f"第 {n} 段" if ink.language=="zh" else f"Clip {n}"
            self.form.addWidget(scope_header(self,c,inset=8,badge_text=title))
            if c.get("crop_override"):
                from .crop_controls import segment_actions
                segment_actions(self, c)
            self.form.addSpacing(13)
        self._appearance_rows(v)
        self._overview_separator()
        top=row(margin=(8,0,8,0))
        head=LineLabel("全片",12,500,ink.secondary)
        head.setFixedHeight(15)
        top.addWidget(head)
        self.form.addLayout(top)
        self.form.addSpacing(7)
        has_keys=any(track(e)=="key" for e in data["effects"])
        next_keys=self.settings and self.settings.value("recorder/keyboard",False,type=bool)
        self._overview_row("keyboard",("已显示" if v.get("key_visible") else "已隐藏") if has_keys else ("下次记录" if next_keys else "未记录"),inline=True)
        self._overview_row("audio",self._audio_summary(),inline=True)
        from .opening_inspector import summary as opening_summary
        self._overview_row("opening",opening_summary(v),inline=True)

    def _overview_separator(self):
        self.form.addSpacing(11)
        l=row(margin=(8,0,8,0))
        l.addWidget(_inspector_hairline())
        self.form.addLayout(l)
        self.form.addSpacing(12)

    def _appearance_rows(self,v,clip=None):
        from .segment_inspector import has_frame, inserted
        data=self.doc.data
        framed=clip is None or has_frame(clip)
        recording=clip is None or not inserted(clip)
        self.layout_framed=framed
        bg=v["background"]
        desc=PATTERNS.get(v["pattern"],v["pattern"]) if bg=="pattern" else {"solid":"纯色","gradient":"渐变","image":"图片","video":"动态壁纸","blur":"画面模糊","none":"无"}.get(bg,bg)
        if framed:self._overview_row("canvas",desc)
        frame=frame_choice(v["frame"])
        radius=v["radius"] if frame=="none" else v.get("frame_inner")
        if radius is None:radius=frame_defaults(frame)["frame_inner"]
        padding,radius=int(v["padding"]*10.8+.5),int(radius+.5)
        summary=f"边距 {padding} · 圆角 {radius}" if ink.language=="zh" else f"Padding {padding} · Radius {radius}"
        self._overview_row("layout",summary if framed else f"{round(v['scale']*100)}%",inline=True)
        if framed:
            names={"none":"无边框","mac":"Windows 窗口","browser":"浏览器","phone":"iPhone","tablet":"iPad"}
            self._overview_row("mockup",names[frame.removesuffix("Dark")])
        self._overview_separator()
        from .cursor_inspector import cursor_name
        cursor=cursor_name(v["cursor"])
        cursor_zoom=f"{round(v['cursor_size'],1):g}"
        if recording and (clip is None or clip.get("pointer")):
            self._overview_row("cursor",cursor if cursor=="隐藏" else (f"{cursor} · {cursor_zoom} 倍" if ink.language=="zh" else f"{tr(cursor)} · {cursor_zoom}×"))
        if recording and (clip.get("camera") if clip else any(c.get("camera") for c in data["clips"])):
            from formats.styles import native_camera
            camera=native_camera(v,data["width"],data["height"])
            camera_label=tr(camera["shape"])+" · "+str(int(camera["size"]*100+.5))+"%"
            self._overview_row("camera",camera_label if not camera["isHidden"] else "已隐藏")
        parts=[]
        for kind,title in (("zoom","缩放"),("tilt","3D")):
            count=sum(e.get("type")==kind for e in data["effects"])
            if count:parts.append(f"{title} {count} 处")
        self._overview_row("motion"," · ".join(parts) or "无")
        from .lens_edits import default_lens,summary as effect_summary
        self._overview_row("screenEffects",effect_summary(data,v,segment=True) if clip else effect_summary(data,default_lens(data)))

    def _clip(self):
        from .segment_inspector import controls
        controls(self)

    def _speed(self, v):
        self.doc.set_speed(self.item, v)
        self.refresh(True)

    def _set_scene(self,values,reason):
        for key in ("frame_title","frame_address"):
            field=self.inputs.get(key)
            if isinstance(field,_FrameText):field.finish()
        with self.doc.edit(reason):
            for key,value in values.items():
                self._style_target(key)[key]=value
                self.values[key]=value
        self.refresh(True)

    def _canvas(self):
        from .inspector_tabs import change, replace_body
        keys=list(PATTERNS)
        if self.background_tab is None:
            self.background_tab=("dynamic" if self.values["pattern"] in keys[5:] else "pattern") if self.values["background"]=="pattern" else "wallpaper"
        def switch(name):
            if self.background_tab==name:return
            order=list(self.tabs.buttons)
            shift=12 if order.index(name)>order.index(self.background_tab) else -12
            with change(self,self.tabs,below=True,shift=shift):
                self.background_tab=name
                replace_body(self,keep,inputs,lambda:self._canvas_source(keys))
        self.tabs=segments([("wallpaper","壁纸","photo"),("pattern","网格","grid"),
                             ("dynamic","动效","waveform.path.ecg.rectangle"),("custom","自定","photo.badge.plus")],
                           self.background_tab,switch,self)
        self.form.addWidget(self.tabs)
        self.form.addSpacing(8)
        keep,inputs=self.form.count(),self.inputs.copy()
        self._canvas_source(keys)

    def _canvas_source(self,keys):
        if self.background_tab in ("pattern","dynamic"):
            def choose(i):
                self._set_scene(dict(background="pattern",pattern=keys[i]),"选择纹理网格" if i<5 else "选择动态背景")
            choices=[]
            for i in (range(5) if self.background_tab=="pattern" else range(5,len(keys))):
                selected=(self.values["background"]=="pattern" and self.values["pattern"]==keys[i])
                choices.append(InspectorTile(self,PATTERNS[keys[i]],i,"pattern",selected,choose))
            self.pattern_grid=ChoiceGrid(self,choices,"pattern")
            self.form.addWidget(self.pattern_grid)
            self.form.addSpacing(18)
            self.slider("图案大小","pattern_scale",.5,5,1.,suffix="×",decimals=2)
            self.form.addSpacing(8)
            self.slider("不透明度","pattern_opacity",0,100,1.,suffix="%",mult=100)
            self.form.addSpacing(9)
        elif self.background_tab=="custom":
            choose=button("选择图片或视频…",self._choose_image,"photo.badge.plus","secondary",14)
            choose.setFixedHeight(28)
            self.form.addWidget(choose)
            self.form.addSpacing(9)
        else:
            self._system_wallpapers()
        self.form.addWidget(line())
        if self.values["background"] in ("image","video"):
            self.form.addSpacing(18)
            self.slider("模糊","background_blur",0,40,0)

    def _system_wallpapers(self):
        import os
        from .inspector_cards import WallpaperChoice, WallpaperStrip, desktop_wallpaper
        head=row()
        title=label("本机壁纸","muted")
        title.setStyleSheet("font-size:11px;font-weight:600;")
        head.addWidget(title)
        head.addStretch()
        head.addWidget(tool("refresh","重新读取本机壁纸",lambda:self.refresh(True),28,13))
        self.form.addLayout(head)
        self.form.addSpacing(10)
        root=Path(os.environ.get("WINDIR","C:/Windows"))/"Web"/"Wallpaper"
        files=sorted((p for p in root.glob("*/*") if p.is_file() and not p.is_symlink() and
                      p.suffix.lower() in (".jpg",".jpeg",".bmp",".png",".webp")),key=lambda p:str(p).lower())
        current=desktop_wallpaper()
        if current:
            files=[current]+[p for p in files if p!=current]
        if files:
            self.form.addWidget(WallpaperStrip(self,files,current,self._select_wallpaper))
            self.form.addSpacing(6)
            group=row()
            group.addWidget(label("全部壁纸","muted"))
            group.addStretch()
            expanded=getattr(self,"full_wallpapers",True)
            def toggle():
                self.full_wallpapers=not expanded
                self.refresh(True)
            expand=button("收起" if expanded else "展开",toggle)
            expand.setToolTip(tr("收起全部壁纸" if expanded else "查看全部壁纸"))
            expand.setStyleSheet(f"padding:0;border:none;background:transparent;color:{ink.secondary};font-size:12px;")
            group.addWidget(expand)
            self.form.addLayout(group)
            if expanded:
                entries=[WallpaperChoice(self,p,self._select_wallpaper,current) for p in files]
                self.form.addWidget(ChoiceGrid(self,entries,"texture"))
        else:
            choose=button("选择图片或视频…",self._choose_image,"photo.badge.plus","secondary",14)
            choose.setFixedHeight(28)
            self.form.addWidget(choose)
        self.form.addSpacing(12)

    def _select_wallpaper(self,path):
        from .media import kind
        self.background_tab="wallpaper"
        self._set_scene(dict(background=kind(path),image=str(path)),"选择壁纸")

    def _choose_image(self):
        path, _ = QFileDialog.getOpenFileName(self, tr("选择图片或视频…"), "", MEDIA_FILTER)
        if path:
            from .media import kind
            if kind(path) in ("image","video"):
                self._select_wallpaper(path)

    def _layout(self):
        self._inline_layout()

    def _mockup(self):
        current=frame_choice(self.values["frame"])
        if current in ("mac","macDark","browser","browserDark"):
            self.prefers_dark_frame=current.endswith("Dark")
        def select(key):
            self._set_scene(frame_defaults(key),"样机")
        choices=[]
        for kind,title in FAMILIES:
            variation=kind+("Dark" if self.prefers_dark_frame and kind in ("mac","browser") else "")
            choices.append(InspectorTile(self,title,variation,"frame",variation==current,select))
        self.frame_grid=ChoiceGrid(self,choices,"frame")
        self.form.addWidget(self.frame_grid)
        self.form.addSpacing(10)
        desktop=current in ("mac","macDark","browser","browserDark")
        if desktop:
            def set_appearance(dark):
                select(current.removesuffix("Dark")+("Dark" if dark else ""))
            style=row(gap=10)
            style.addWidget(label("外观","muted"))
            style.addStretch()
            surface=segments([(False,"浅色","sun"),(True,"深色","moon")],self.prefers_dark_frame,set_appearance,self)
            surface.setFixedWidth(190)
            style.addWidget(surface)
            self.form.addLayout(style)
            self.form.addSpacing(10)
        reset=row()
        reset.addStretch()
        restore=button("还原样式",lambda:select(current),"refresh","",13)
        restore.setToolTip(tr("恢复当前样机的默认外观，保留标题和网址"))
        restore.setFixedSize(max(90,restore.fontMetrics().horizontalAdvance(restore.text())+34),28)
        reset.addWidget(restore)
        self.form.addLayout(reset)
        if desktop:
            self.form.addSpacing(10)
            title,key,hint=("窗口标题","frame_title","可留空") if current.startswith("mac") else ("网址或文字","frame_address","example.com")
            entry=row(gap=10)
            name=LineLabel(title,11,500,ink.secondary)
            name.setFixedWidth(62)
            entry.addWidget(name)
            if key=="frame_title":
                from PySide6.QtGui import QIcon,QPixmap
                from engine.window_icon import icon_image
                image=icon_image(self.values.get("frame_icon"))
                tip="更换窗口图标…" if image is not None else "选择窗口图标…"
                pick=tool("photo.badge.plus",tip,self._pick_window_icon,28,18)
                if image is not None:
                    pick.setProperty("glyph",None)
                    pick.setIcon(QIcon(QPixmap.fromImage(image)))
                self.inputs["frame_icon"]=pick
                entry.addWidget(pick)
                if image is not None:
                    clear_icon=tool("close","移除窗口图标",lambda:self._set_scene({"frame_icon":""},"移除窗口图标"),20,12)
                    clear_icon.setObjectName("clearWindowIcon")
                    entry.addWidget(clear_icon)
            field=_FrameText(self,key,title,hint)
            entry.addWidget(field,1)
            self.inputs[key]=field
            self.form.addLayout(entry)
        if current!="none":
            self.form.addSpacing(14)
            self.slider("框体比例","frame_scale",.6,1.6,1.,suffix="×",decimals=2)
            if desktop:
                self.form.addSpacing(4)
                self.slider("顶栏高度","toolbar_scale",.65,1.6,1.,suffix="×",decimals=2)
            self.form.addSpacing(4)
            self.slider("框体外圆角","frame_outer",0,160,frame_defaults(current)["frame_outer"],caption="外圆角")
        self.form.addSpacing(9)
        self.form.addWidget(line())

    def _pick_window_icon(self):
        from engine.window_icon import import_icon
        path,_=QFileDialog.getOpenFileName(self,tr("选择窗口图标…"),"",
            tr("图片")+" (*.ico *.png *.webp *.jpg *.jpeg *.bmp)")
        if not path:return
        try:
            value=import_icon(path)
        except (OSError,ValueError):
            from .dialogs import alerts
            alerts(self,tr("导入失败"),tr("无法读取窗口图标。"))
            return
        self._set_scene({"frame_icon":value},"更换窗口图标")

    def _cursor(self):
        from .cursor_inspector import controls
        controls(self)

    def _camera(self):
        from .camera_inspector import controls
        controls(self)

    def _back_hint(self):
        from .keymap import label_for
        key=label_for(getattr(self.window(),"_shortcuts",{}),"back","Alt+Left")
        title=tr("返回这一段（Alt+Left）" if self.back_target is not None else "返回设置（Alt+Left）")
        self.back.setToolTip(title.replace("Alt+Left",key))
        self.back.setAccessibleName(self.back.toolTip())

    def refresh_shortcut_hints(self):
        self._back_hint()
        if self.page == "clip" and "clip_split" in self.inputs:
            from .segment_inspector import sync_position
            sync_position(self, self.doc.position, force=True)
        if self.page == "keyboard" and "key_track" in self.inputs:
            self._track_hint(self.inputs["key_track"])

    def _track_hint(self, show):
        from .keymap import labels
        bindings=labels(getattr(self.window(),"_shortcuts",{}))
        text=tr("选中提示后可拖动两端，或用 %@、%@ 修剪，%@ 分割，%@ 删除。")
        for cmd,key in (("trim_left","Q"),("trim_right","W"),("split","S"),("delete","Delete")):
            text=text.replace("%@",bindings.get(cmd,key),1)
        show.setToolTip(text)

    def _keyboard(self):
        from engine.keyboard import has_recorded_activity
        self.form.setSpacing(4)
        data=self.doc.data
        if any(track(e)=="key" for e in data["effects"]):
            from .keyboard_track import KeyActions
            host=self.window()
            selected=next((e for e in self.doc.selected() if track(e)=="key"),None)
            if selected and len(self.doc.selection)==1:
                self.inputs["key_actions"]=KeyActions(host,selected)
                self.form.addWidget(self.inputs["key_actions"])
                self.form.addSpacing(3)
                self.form.addWidget(line())
                self.form.addSpacing(3)
            self.check("显示键盘提示（全片）","key_visible",True,True).setObjectName("editor.cursor.keyboardHints")
            if self.values.get("key_visible",True):
                self.slider("提示大小","key_scale",50,160,1.,"%",100)
                self.slider("背景不透明度","key_background_opacity",0,100,.81,"%",100)
                self.slider("整体不透明度","key_opacity",0,100,1.,"%",100)
                for key,stem in (("key_scale","scale"),("key_background_opacity","backgroundOpacity"),("key_opacity","opacity")):
                    measurements.identify(self.inputs[key],"editor.keyboard."+stem)
            timeline=getattr(host,"timeline",None)
            show=self.check("展开按键轨道","key_track",value=bool(timeline and timeline.keys_expanded),
                            fn=lambda value:timeline.set_keys_expanded(value) if timeline else None)
            show.setObjectName("editor.keyboard.track")
            self._track_hint(show)
            self.form.addSpacing(3)
            self.form.addWidget(line())
            self.form.addSpacing(3)
        else:
            trimmed=any(has_recorded_activity(c) for c in data["clips"])
            text=("原片有键盘标记，当前剪辑没有保留输入片段。调整裁剪范围后可显示提示。" if trimmed else
                  "这段录屏没有按键记录，无法生成按键提示和打字声。录制时键盘图标变蓝表示已记录。")
            self._parameter_note(text).setObjectName("editor.cursor.keyboardUnavailable")
        def enable(value):
            if self.settings:
                self.settings.setValue("recorder/keyboard",bool(value))
                self.settings.sync()
            if self.page=="home" and not any(track(e)=="key" for e in data["effects"]):
                self.update_summary("keyboard","下次记录" if value else "未记录")
        active=self.settings.value("recorder/keyboard",False,type=bool) if self.settings else False
        toggle=self.check("下次录制时记录按键","record_next",value=active,fn=enable)
        toggle.setObjectName("editor.keyboard.recordNext")
        toggle.setEnabled(self.settings is not None)
        self._parameter_note("只记录常用快捷键和可编辑区域的敲击时间。不保存文字，跳过安全输入。")

    def _parameter_note(self,text):
        note=label(text,"muted")
        note.setWordWrap(True)
        note.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Fixed)
        note.setStyleSheet("font-size:11px;")
        note.ensurePolished()
        def fit():
            width=note.width() if 120<=note.width()<=500 else 290
            rect=note.fontMetrics().boundingRect(0,0,width,1000,
                int(Qt.TextFlag.TextWordWrap)|int(Qt.AlignmentFlag.AlignLeft),note.text())
            lines=max(1,round(rect.height()/max(1,note.fontMetrics().lineSpacing())))
            height=14*lines
            if rect.height()>height:
                f=note.font()
                f.setPixelSize(11)
                f.setHintingPreference(f.HintingPreference.PreferNoHinting)
                note.setFont(f)
            if note.minimumHeight()!=height:note.setFixedHeight(height)
        note.resizeEvent=lambda event:fit()
        fit()
        self.form.addWidget(note)
        return note

    def update_summary(self,key,summary):
        if key in self.home_rows:
            describe(self.home_rows[key],summary)
            detail=self.home_rows[key].findChild(QLabel,"editor.summary."+key)
            if detail:detail.setText(tr(summary))

    def _audio(self):
        self.slider("总音量", "volume", 0, 300, suffix="%", mult=100)
        self.check("统一响度", "match_loudness")
        self.section("系统声音", "speaker")
        self.slider("音量", "system_volume", 0, 300, suffix="%", mult=100)
        self.check("静音", "system_muted")
        self.section("麦克风", "microphone")
        self.slider("音量", "mic_volume", 0, 300, suffix="%", mult=100)
        self.check("静音", "mic_muted")
        self.section("摄像头", "camera")
        self.slider("音量", "camera_volume", 0, 300, suffix="%", mult=100)
        self.nav("配乐", "waveform", lambda: self.action.emit("music"))
        self.nav("录制旁白", "microphone", lambda: self.action.emit("voice"))
        if self.global_style:
            from .sound_picker import Picker,TITLES
            self.form.addWidget(line())
            self.sound_pickers=[Picker(self,name,Switch) for name in TITLES]
        for key, title in (
            ("camera", "摄像头"),
            ("pointer", "光标"),
            ("microphone", "麦克风"),
            ("system_audio", "系统声音"),
        ):
            if self.item.get(key):

                def update(v, k=key):
                    with self.doc.edit("时间对齐", ("offset", k)):
                        self.item.setdefault("offsets", {})[k] = v

                self.slider(
                    title + "偏移",
                    key + "_offset",
                    -3000,
                    3000,
                    0,
                    "ms",
                    1000,
                    fn=update,
                    value=self.item.get("offsets", {}).get(key, 0),
                )

    def place_movement(self,mode,at,end=None):
        from .movement_edits import place
        return place(self,mode,at,end)

    def _motion(self):
        from .motion_inspector import home
        home(self)

    def _screenEffects(self):
        from .lens_inspector import controls
        controls(self,"programme" if self.global_style else "segment")

    def _opening(self):
        from .opening_inspector import build
        build(self,False)

    def _effect(self):
        e = self.item
        k = e["type"]
        if k in ("zoom","tilt"):
            from .motion_inspector import shot_page
            return shot_page(self)
        if k=="screen_effects":
            from .lens_inspector import controls
            return controls(self,"range")
        if k == "camera_motion":
            from .camera_inspector import motion_controls
            return motion_controls(self)
        if k == "video":
            from .video_inspector import video_controls
            return video_controls(self)
        if k == "audio":
            from .audio_inspector import clip_controls
            return clip_controls(self)
        if k=="key" and e.get("activity"):
            self.form.addWidget(label(e["text"],"section"))
            self.check("隐藏","hidden")
            if e["activity"]=="typing":
                self.check("静音","muted")
            self.nav("按键","keyboard",lambda:self.show_page("keyboard"))
            self.form.addWidget(button("删除",lambda:self.action.emit("delete"),"trash","danger"))
            return
        if k == "motion" and e.get("html_path") and getattr(self,"motion_editor",None):
            return self.motion_editor.controls(self)
        if k == "subtitle":
            from .captions import cue_controls
            return cue_controls(self)
        if (k=="text" and e.get("face")) or k=="image":
            from .sticker_inspector import sticker_controls
            return sticker_controls(self)
        if k in ("spotlight","blur"):
            from .mask_inspector import mask_controls
            return mask_controls(self)
        if k in ("text", "key", "marker") or k == "motion" and not e.get("path"):
            self.text("文字" if k != "marker" else "标记名称", "text")
        self.hint(timecode(e["start"]) + " – " + timecode(finish(e)))
        if k in ("text", "key") or k == "motion" and not e.get("path"):
            self._title_style()
        elif k == "marker":
            self.slider("范围", "duration", 0, self.doc.duration - e["start"], 0.0, "s", 1, 2)
        elif e.get("path"):
            self.hint(Path(e["path"]).name)
            if k != "audio":
                self.slider("透明度", "opacity", 0, 100, 1.0, "%", 100)
                self.slider("旋转", "rotation", -180, 180, 0.0, "°")
                self.slider("圆角", "radius", 0, 140, 0.0, "px")
                self.pick("填充", "fit", {"contain": "适应", "cover": "填满", "stretch": "拉伸"}, "contain")
                self.check("镜像", "mirror")
                self.pick(
                    "形状",
                    "shape",
                    {"rectangle": "矩形", "rounded": "圆角矩形", "circle": "圆形"},
                    "rectangle",
                )
                if k == "motion":
                    self.nav("编辑动效", "code", lambda: self.action.emit("edit_motion"))
            if k in ("audio", "video"):
                self.slider("音量", "volume", 0, 300, 1.0, "%", 100)
                self.check("静音", "muted")
                self.slider("速度", "speed", 0.1, 10.0, 1.0, "×", 1, 2)
            self.slider("淡入", "fade_in", 0, min(10, e["duration"]), 0.0, "s", 1, 1)
            self.slider("淡出", "fade_out", 0, min(10, e["duration"]), 0.0, "s", 1, 1)
        if k not in ("audio", "marker", "subtitle"):
            self.section("位置", "move")
            self.slider("水平", "x", 0, 100, 0.5, "%", 100)
            self.slider("垂直", "y", 0, 100, 0.5, "%", 100)
            if k not in ("zoom", "text", "key", "tilt"):
                self.slider("宽度", "w", 1, 200, 0.32, "%", 100)
                self.slider("高度", "h", 1, 200, 0.22, "%", 100)
        self.form.addWidget(line())
        self.form.addWidget(
            button(
                "删除字幕" if k == "subtitle" else "删除",
                lambda: self.action.emit("delete"),
                "trash",
                "danger",
            )
        )

    def _title_style(self):
        self.section("样式","text")
        r = row(gap=5)
        from ui_popups import prepare_combo
        combo = prepare_combo(QFontComboBox())
        combo.setMinimumWidth(20)
        combo.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        combo.setCurrentText(self.item.get("font") or ink.family)
        combo.currentFontChanged.connect(lambda f: self._write("font", f.family()))
        r.addWidget(combo, 1)
        b = tool("bold", "粗体", size=25, check=True)
        b.setChecked(self.item.get("bold", True))
        b.toggled.connect(lambda checked: self._write("bold", checked))
        r.addWidget(b)
        self.form.addLayout(r)
        self.color("文字颜色", "color")
        self.slider("字号", "size", 1, 15, 52, "%", 100 / 1080, 1)
        self.slider("底框", "box", 0, 100, 0., "%", 100)
        self._segments(
            {"none": "无", "fade": "淡入", "rise": "上浮", "pop": "弹出", "typewriter": "打字"},
            self.item.get("animation", "none"),
            lambda v: self._write("animation", v),
        )
        self.pick("对齐", "align", {"left": "左对齐", "center": "居中", "right": "右对齐"}, "center")
        self.slider("描边", "outline", 0, 16, 0.0, "px")
        self.color("描边颜色", "outline_color", "#000000")
        self.color("底框颜色", "box_color", "#000000")

