"""EditorScenePresetScopeSheet.swift. Selection, all-clips mode and application."""

from __future__ import annotations

from pathlib import Path
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QPainter, QColor, QPen
from PySide6.QtWidgets import QFrame, QScrollArea, QWidget
from formats.common import PRIMARY

from . import scene_store as store
from .app_dialog import DocumentSheet, alpha, text_label
from .document import finish
from .editor_tools import LEFT, RIGHT, ToolRow, chrome, rounded, row_wash
from .export_choices import Segments
from .recording_sheet import OptionToggle
from .scene_presets import SheetButton, IconButton
from .theme import font, glyph, ink, tr


class CropToggle(OptionToggle):
    def __init__(self, owner, settings, default):
        super().__init__(tr("新录制也使用星标预设的裁剪"))
        self.setParent(owner)
        self.setFixedWidth(236)
        self.setChecked(settings.value(store.WITH_CROP, "") == default)
        self.toggled.connect(lambda state: settings.setValue(store.WITH_CROP,default if state else ""))


def clock(value):
    n = int(max(0,value) * 100 + .5)
    return f"{n//6000}:{n//100%60:02d}.{n%100:02d}"


def ratio_message(scene, data):
    ratio = scene.get("ratio")
    if not ratio or (ratio == data.get("ratio") and
                     (ratio != "自定义" or store.custom(data) == store.custom(scene))):
        return ""
    if ratio == "适应":
        return tr("全片画布将适应素材")
    if ratio == "自定义":
        ratio = ":".join(f"{n:g}" for n in store.custom(scene))
    return tr("全片画布将调整为 %@").replace("%@", ratio)


class SegmentRow(ToolRow):
    def __init__(self, owner, panel, clip, index, recording):
        is_device = recording.get("mode") == "device"
        if clip.get("inserted_id"):
            name = clip.get("name") or Path(clip["path"]).name or tr("黑场")
            self.symbol = "film"
        elif is_device:
            name = tr("设备录制")
            self.symbol = "iphone"
        else:
            name = tr("本项目录制") if clip.get("source_id",PRIMARY)==PRIMARY else recording.get("name") or "—"
            self.symbol = "video" if recording.get("mode") == "camera" else "display"
        label = tr("第 %lld 段 · %@").replace("%lld", str(index+1)).replace("%@",name)
        super().__init__(owner, label, lambda:panel.toggle(clip["id"]))
        self.span = clock(clip["start"]) + " – " + clock(finish(clip))
        self.stamp = clock(clip["duration"])
        self.setAccessibleName(f"{label} · {self.span} · {self.stamp}")
        self.setFixedSize(396,54)

    def paintEvent(self, event):
        selected = self.property("selected")
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            if selected:
                rounded(p, self.rect(), 7, alpha(ink.action,.10))
            else:
                row_wash(p,self,7)
            p.setPen(QPen(alpha(ink.action,.52) if selected else chrome(.10),1))
            p.drawRoundedRect(QRectF(.5,.5,self.width()-1,self.height()-1),7,7)
            p.setPen(QPen(QColor(ink.action) if selected else chrome(.24),1))
            p.setBrush(QColor(ink.action if selected else ink.raised))
            p.drawRoundedRect(QRectF(10.5,20,14,14),4,4)
            if selected:
                glyph(p,"checkmark",QRectF(12.5,22,10,10),"white")
            rounded(p,QRectF(35,12.5,31,29),5,chrome(.058))
            glyph(p,self.symbol,QRectF(42,18.5,17,17),ink.action if self.symbol=="iphone" else ink.secondary)
            p.setPen(QColor(ink.title))
            p.setFont(font(12,True))
            title = p.fontMetrics().elidedText(self.text(),Qt.TextElideMode.ElideMiddle,242)
            p.drawText(QRectF(76,11,242,15),LEFT,title)
            p.setPen(QColor(ink.secondary))
            p.setFont(font(10,mono=True))
            p.drawText(QRectF(76,30,242,13),LEFT,self.span)
            p.setFont(font(11,mono=True))
            p.drawText(QRectF(318,0,68,54),RIGHT,self.stamp)


class SceneScope(DocumentSheet):
    def __init__(self, editor, scene):
        super().__init__(editor, "应用场景预设", 436, radius=12)
        self.editor, self.scene = editor, scene
        data = editor.doc.data
        self.clips = data["clips"]
        self.all_ids = {c["id"] for c in self.clips}
        self.ids = set(editor.doc.selection) & self.all_ids
        if not self.ids and (clip := store.current_clip(editor.doc)):
            self.ids.add(clip["id"])
        self.title = self.line(tr("应用场景预设"),65,19,300,20,16,600,ink.title)
        self.name = self.line(scene["name"],65,42,300,15,12)
        self.close_button = IconButton(self,"关闭应用范围","close",self.reject,15)
        self.close_button.setFixedSize(46,28)
        self.close_button.move(370,19)
        self.line(tr("应用范围"),20,73,396,15,12)
        self.mode = Segments("应用范围", {False:"选中片段", True:"全部片段"}, False)
        self.mode.setParent(self)
        self.mode.setFixedHeight(30)
        self.mode.setGeometry(20,96,396,30)
        self.mode.currentIndexChanged.connect(self.refresh)
        y = 134
        self.aspect = ratio_message(scene, data)
        if self.aspect:
            self.line(self.aspect,39,y,377,14,11)
            y += 22
        self.note = self.line("",20,y,396,14,11)
        if scene.get("version", 1) >= 3:
            y += 22
        else:
            self.note.hide()
        y += 7
        self.rows = []
        view = QScrollArea(self)
        view.setFrameShape(QFrame.Shape.NoFrame)
        view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        view.setStyleSheet("QScrollArea,QScrollArea > QWidget > QWidget{border:0;background:transparent;}")
        area = QWidget()
        records = {r["id"]:r for r in data.get("recordings",())}
        for i,clip in enumerate(self.clips):
            row = SegmentRow(area, self, clip, i, records.get(clip.get("source_id"),{}))
            row.move(0, i*60+1)
            self.rows.append(row)
        area.setFixedSize(396, max(0,len(self.rows)*60-4))
        view.setGeometry(20, y, 396, min(area.height(), 296))
        view.setWidget(area)
        area.setAutoFillBackground(False)
        view.viewport().setAutoFillBackground(False)
        y += view.height()+16
        self.count = self.line("",20,y,166,30,11)
        self.cancel = SheetButton(self, "取消", self.reject, "ghost")
        self.apply = SheetButton(self, "应用到全部片段", self.accept, "primary", 30)
        self.apply.move(0, y)
        self.setFixedHeight(y + 48)
        self.refresh()

    def line(self,text,x,y,w,h,size,weight=400,color=None):
        label = text_label(text,size,weight,color or ink.secondary)
        label.setParent(self)
        label.setGeometry(x,y,w,h)
        return label

    def selected(self):
        return self.all_ids if self.mode.currentData() else self.ids

    def toggle(self, ident):
        if self.mode.currentData():
            self.ids = self.all_ids.copy()
            self.mode.setCurrentIndex(0)
        self.ids.symmetric_difference_update({ident})
        self.refresh()

    def refresh(self, *_):
        ids = self.selected()
        for clip,row in zip(self.clips,self.rows):
            row.setProperty("selected",clip["id"] in ids)
            row.update()
        n = len(ids)
        self.note.setText(tr("同时应用全片按键提示和交互音效" if n==len(self.clips)
                             else "只更新所选片段的外观，保留全片按键提示和音效"))
        self.count.setText(tr("已选 %lld 个片段").replace("%lld",str(n)) if n else tr("请选择片段"))
        self.apply.setEnabled(n>0)
        self.apply.update_title(tr("应用到全部片段") if self.mode.currentData()
                                else tr("应用到 %lld 个片段").replace("%lld",str(n)))
        self.apply.move(416-self.apply.width(), self.apply.y())
        self.cancel.move(self.apply.x()-8-self.cancel.width(), self.apply.y()+1)

    def accept(self):
        if self.selected():
            super().accept()

    def paintEvent(self,event):
        super().paintEvent(event)
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            rounded(p,QRectF(20,19,34,34),8,chrome(.058))
            glyph(p,"layers",QRectF(28,27,18,18),ink.secondary)
            if self.aspect:
                glyph(p,"aspect",QRectF(20,135,13,13),ink.secondary)


def choose_scope(editor, scene):
    editor.monitor.pause()
    clips = editor.doc.data["clips"]
    if len(clips) == 1:
        ids = {clips[0]["id"]}
    elif clips:
        sheet = SceneScope(editor, scene)
        try:
            if not sheet.exec():
                return
            ids = sheet.selected()
        finally:
            sheet.deleteLater()
    else:
        return
    try:
        if store.apply_scene(editor.doc, scene, ids):
            editor._saved_scene = None
            editor.header.refresh()
            editor.inspector.refresh()
            editor.notify(tr("已将「%@」应用到 %lld 个片段").replace("%@",scene["name"]).replace("%lld",str(len(ids))))
    except (ValueError, RuntimeError, OSError) as exc:
        editor.notify(str(exc))

