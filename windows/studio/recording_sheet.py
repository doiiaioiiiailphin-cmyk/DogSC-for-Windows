"""Original recording-source import controls and asynchronously decoded cards."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QAbstractButton, QButtonGroup, QFrame, QLabel,
                               QScrollArea, QSizePolicy, QWidget)

from . import media, recordings
from .app_dialog import DialogButton, Surface, alpha, text_label
from .jobs import Job, image_bgr, thumb_pool
from .theme import col, font, glyph, icon, ink, row, tr


def _mark(symbol, size, color):
    label = QLabel()
    label.setFixedSize(size, size)
    label.setPixmap(icon(symbol,size,color).pixmap(QSize(size,size),label.devicePixelRatioF()))
    return label


def _metadata(item):
    length = max(0,int(item.get("source_duration") or 0))
    parts = [f"{length//60}:{length%60:02d}"]
    width, height = item.get("width"),item.get("height")
    if width and height:
        parts.append(f"{int(width)} × {int(height)}")
    if item.get("fps"):
        parts.append(f"{round(item['fps'])} fps")
    return "  ·  ".join(parts)


def _size(amount):
    for suffix in ("bytes","KB","MB","GB","TB"):
        if amount < 1000 or suffix=="TB":
            return f"{round(amount, 1):g} {suffix}"
        amount /= 1000


def _copy_cost(previews, destination, others, cancel):
    paths = {Path(item[k]) for source in previews
             for item in (source.items if others else source.items[:1])
             for k in recordings.TRACK_KEYS if item.get(k)}
    total, crosses = 0, False
    for path in paths:
        if cancel():
            return 0
        try:
            total += path.stat().st_size
            crosses |= path.drive.casefold() != destination.drive.casefold()
        except OSError:
            continue
    return total if crosses else 0


class _Thumbnail(QWidget):
    def __init__(self):
        super().__init__()
        self.setFixedSize(94,58)
        self.frame = None

    def paintEvent(self, _):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            box = QRectF(self.rect())
            mask = QPainterPath()
            mask.addRoundedRect(box,6.,6.)
            p.setClipPath(mask)
            p.fillRect(box,alpha(ink.title,.08))
            if self.frame:
                p.drawImage(box,self.frame)


class _Project(QFrame):
    def __init__(self, preview):
        super().__init__()
        self.preview = preview
        self.task = None
        self.setObjectName("recordingCard")
        self.setStyleSheet("QFrame#recordingCard{border:0;border-radius:11px;background:"+
                           alpha(ink.title,.058).name(QColor.NameFormat.HexArgb)+";}")
        line = row(self,10,12)
        self.image = _Thumbnail()
        line.addWidget(self.image)
        details = col(gap=4)
        self.title = text_label(preview.name,13,600)
        self.title.setMinimumWidth(0)
        self.title.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Preferred)
        details.addWidget(self.title)
        self.meta = text_label(_metadata(preview.items[0]),11,color=ink.secondary)
        details.addWidget(self.meta)
        self.tags = {}
        badges = row(gap=10)
        for key,label,symbol in (("pointer","鼠标","cursorarrow"),("microphone","麦克风","mic"),
                                 ("camera","摄像头","video")):
            item = self.tags[key] = QWidget()
            info = row(item,gap=4)
            info.addWidget(_mark(symbol,12,ink.body))
            info.addWidget(text_label(tr(label),11,color=ink.body))
            badges.addWidget(item)
        badges.addStretch()
        details.addLayout(badges)
        line.addLayout(details,1)
        self.set_others(False)

    def set_others(self, value):
        rows = self.preview.items if value else self.preview.items[:1]
        for key,item in self.tags.items():
            item.setVisible(any(row.get(key) for row in rows))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.title.setText(self.title.fontMetrics().elidedText(
            self.preview.name,Qt.TextElideMode.ElideMiddle,max(1,self.width()-126)))

    def load(self):
        path = self.preview.items[0].get("path")
        if not path or self.task or self.image.frame is not None:
            return
        def read(progress,cancel):
            if cancel():
                return
            details = media.probe(path)
            if cancel():
                return
            return details,image_bgr(media.thumbnail(path,0.,188,116))

        def loaded(value):
            if self.task is None or not value:
                return
            details,self.image.frame = value
            self.meta.setText(_metadata({**self.preview.items[0], **details}))
            self.image.update()
            self.task = None
        self.task = Job(read,loaded,executor=thumb_pool)

    def cancel(self):
        if self.task:
            self.task.cancel()
            self.task = None


class OptionToggle(QAbstractButton):
    def __init__(self,title):
        super().__init__()
        self.setText(title)
        self.setAccessibleName(title)
        self.setFixedHeight(30)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Fixed)
        self.setCheckable(True)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def paintEvent(self, _):
        with QPainter(self) as p:
            if not self.isEnabled():
                p.setOpacity(.48)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setFont(font(13))
            p.setPen(QColor(ink.secondary))
            p.drawText(self.rect().adjusted(0,0,-39,0), Qt.AlignmentFlag.AlignVCenter |
                       Qt.AlignmentFlag.AlignLeft,self.text())
            active = self.isChecked()
            rail = QRectF(self.width()-31,6,31,18)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(ink.action) if active else alpha(ink.title,.22 if self.underMouse() else .15))
            p.drawRoundedRect(rail,9,9)
            width = 17 if self.isDown() else 14
            thumb = QRectF(rail.right()-width-2 if active else rail.left()+2,8,width,14)
            p.setBrush(alpha("black",.15))
            p.drawRoundedRect(thumb.translated(0,.5),7,7)
            p.setBrush(QColor(ink.inverse if active else "white"))
            p.drawRoundedRect(thumb,7,7)
            if self.hasFocus() and self.testAttribute(Qt.WidgetAttribute.WA_KeyboardFocusChange):
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(QPen(QColor(ink.focus),1.))
                p.drawRoundedRect(rail.adjusted(.5,.5,-.5,-.5),8.5,8.5)


class _Segment(QAbstractButton):
    def __init__(self,title,symbol):
        super().__init__()
        self.setText(tr(title))
        self.setAccessibleName(self.text())
        self.setToolTip(self.text())
        self.symbol = symbol
        self.setCheckable(True)
        self.setFixedHeight(26)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Fixed)

    def paintEvent(self, _):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            if not self.isEnabled():
                p.setOpacity(.48)
            p.setPen(Qt.PenStyle.NoPen)
            if self.isChecked() or self.underMouse():
                p.setBrush(QColor(ink.raised) if self.isChecked() else alpha(ink.title,.07))
                p.drawRoundedRect(QRectF(self.rect()),7,7)
            face = font(13,self.isChecked())
            if not self.isChecked():
                face.setWeight(QFont.Weight.Medium)
            p.setFont(face)
            color = ink.title if self.isChecked() or self.underMouse() else ink.secondary
            label_width = p.fontMetrics().horizontalAdvance(self.text())
            x = (self.width() - 19 - label_width)/2
            glyph(p,self.symbol,QRectF(x,6.5,13.,13.),color)
            p.setPen(QColor(color))
            p.drawText(QRectF(self.rect()).adjusted(19,0,0,0),Qt.AlignmentFlag.AlignCenter,self.text())


class EditorButton(DialogButton):
    def __init__(self,title,callback,primary=False,height=32):
        super().__init__(title,callback,"primary" if primary else "ghost",sheet=True)
        self.setFixedHeight(height if primary else 28)

    def _font(self):
        face = font(12,self.role=="primary")
        if self.role!="primary":
            face.setWeight(QFont.Weight.Medium)
        return face

    def sizeHint(self):
        return QSize(QFontMetrics(self._font()).horizontalAdvance(self.text())
                     +(26 if self.role=="primary" else 20),self.height())


class RecordingImport(Surface):
    def __init__(self,parent,previews):
        from speech._voice_ui import _Ring
        title = (tr("导入录屏项目") if len(previews)==1 else
                 tr("导入 %ld 个录屏项目").replace("%ld",str(len(previews))))
        super().__init__(parent,title,472,radius=16)
        self.previews = previews
        self.perform = None
        self.result_value = None
        self.job = self.estimate = None
        self.cost = 0
        self.cards = []
        self.closed = False
        body = col(self,22,15)
        heading = col(gap=6)
        heading.addWidget(text_label(title,17,600))
        note = text_label(tr("只导入录制和标记，来源项目的剪辑、字幕和其他素材保持独立。"),12,
                          color=ink.secondary,wrap=True)
        note.setFixedWidth(self.width()-44)
        heading.addWidget(note)
        body.addLayout(heading)
        cards = QWidget()
        stack = col(cards,0,6)
        for entry in previews:
            card = _Project(entry)
            self.cards.append(card)
            stack.addWidget(card)
        if len(previews)>3:
            area = QScrollArea()
            area.setWidgetResizable(True)
            area.setFrameShape(QFrame.Shape.NoFrame)
            area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            area.setFixedHeight(246)
            area.setWidget(cards)
            body.addWidget(area)
        else:
            body.addWidget(cards)
        count = sum(len(x.items)-1 for x in previews)
        self.others = OptionToggle(tr("同时导入来源项目中的其他 %ld 段录制").replace("%ld",str(count)))
        self.others.setVisible(count>0)
        self.others.toggled.connect(self._others_changed)
        body.addWidget(self.others)
        method = col(gap=9)
        base = QFrame()
        base.setObjectName("method")
        base.setStyleSheet(f"QFrame#method{{border-radius:9px;background:{ink.inset};}}")
        methods = row(base,2,2)
        group = QButtonGroup(self)
        self.copy = _Segment("独立保存","doc.on.doc")
        self.link = _Segment("引用原文件","link")
        for opt in (self.copy,self.link):
            group.addButton(opt)
            methods.addWidget(opt,1)
        self.copy.setChecked(True)
        self.copy.toggled.connect(self._description)
        method.addWidget(base)
        desc = QWidget()
        desc.setMinimumHeight(35)
        detail = row(desc,gap=7)
        self.mark = QLabel()
        self.mark.setFixedSize(13,17)
        detail.addWidget(self.mark,0,Qt.AlignmentFlag.AlignTop)
        self.description = text_label("",12,color=ink.secondary,wrap=True)
        self.description.setFixedWidth(self.width()-64)
        detail.addWidget(self.description,1,Qt.AlignmentFlag.AlignTop)
        method.addWidget(desc)
        self._description()
        body.addLayout(method)
        self.error = text_label("",12,color=ink.signal,wrap=True)
        self.error.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.error.hide()
        body.addWidget(self.error)
        footer = row(gap=8)
        self.ring = _Ring()
        footer.addWidget(self.ring)
        self.status = text_label("",11,color=ink.secondary)
        footer.addWidget(self.status)
        footer.addStretch()
        self.cancel = EditorButton("取消",self.reject)
        self.start = EditorButton("导入",self.accept,True)
        footer.addWidget(self.cancel)
        footer.addWidget(self.start)
        body.addLayout(footer)
        self._set_busy(False)
        self.adjustSize()

    def _description(self):
        copying = self.copy.isChecked()
        self.mark.setPixmap(icon("folder" if copying else "link",13,ink.secondary).pixmap(
            QSize(13,13),self.devicePixelRatioF()))
        if not copying:
            text = tr("不复制录制。移动、删除来源项目或断开磁盘后，素材将无法使用。")
        elif self.cost:
            text = tr("与本项目不在同一磁盘，导入会复制约 %@ 素材。").replace("%@",_size(self.cost))
        else:
            text = tr("移走来源项目也能用。同一磁盘支持时，两个项目共享存储空间。")
        self.description.setText(text)
        if self.isVisible():
            self.adjustSize()

    def _others_changed(self):
        others = self.others.isChecked()
        for card in self.cards:
            card.set_others(others)
        self.cost = 0
        self._description()
        destination = getattr(self.parentWidget(),"origin",None)
        if destination is None:
            destination = getattr(getattr(self.parentWidget(),"host",None),"data",None)
        if self.estimate:
            self.estimate.cancel()
            self.estimate = None
        if destination and self.isVisible():
            def ready(cost):
                if self.estimate is job and not self.closed:
                    self.cost = cost
                    self._description()
                    self.estimate = None
            self.estimate = job = Job(lambda p,c:_copy_cost(self.previews,Path(destination),others,c),ready)

    def showEvent(self, event):
        super().showEvent(event)
        for card in self.cards:
            card.load()
        self._others_changed()

    def _set_busy(self,busy):
        self.ring.setVisible(busy)
        self.status.setText(tr("正在导入录制…" if busy else "一步导入，Ctrl+Z 可撤销"))
        for control in (self.others,self.copy,self.link,self.cancel):
            control.setEnabled(not busy)
        self.start.setEnabled(not busy and bool(self.previews))

    def accept(self):
        if self.job or not self.previews:
            return
        if self.perform is None:
            return super().accept()
        self._set_busy(True)
        self.error.hide()
        copy,others = self.copy.isChecked(),self.others.isChecked()
        perform = self.perform
        self.job = Job(lambda p,c:perform(copy,others,p,c),self._complete,self._failed)

    def _complete(self,value):
        self.job = None
        self.result_value = value
        super().accept()

    def _failed(self,exc):
        self.job = None
        self._set_busy(False)
        self.error.setText(tr(str(exc)))
        self.error.show()
        self.adjustSize()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return,Qt.Key.Key_Enter):
            self.accept()
        else:
            super().keyPressEvent(event)

    def reject(self):
        if not self.job:
            super().reject()

    def done(self, result):
        if self.job:
            return
        self.closed = True
        if self.estimate:
            self.estimate.cancel()
        for card in self.cards:
            card.cancel()
        super().done(result)


def relinked(project, source, info):
    """Plan a single relink, validating every use before publishing any changes."""
    from . import storage
    target = info["path"]
    kind = media.kind(source)
    if kind != media.kind(target) or info["kind"] != kind:
        raise ValueError(tr("请选择相同类型的素材。"))
    new = storage.map_files(project,lambda old:target if old==source else old)
    aspect = info["width"]/info["height"] if info.get("width") and info.get("height") else None
    for collection in ("clips","effects","recordings"):
        for old,item in zip(project.get(collection,()),new.get(collection,())):
            for edit in (item.get("element_edits") or {}).values():
                if isinstance(edit,dict) and edit.get("image")==source:
                    edit["image"]=target
            if old.get("path")!=source:
                continue
            if kind=="video" and collection!="recordings":
                start = float(old.get("in",0))
                duration = float(old.get("duration",0))
                end = start + duration * max(0.,float(old.get("speed",1.)))
                if start >= info["duration"] or end > info["duration"] + 1./120000.:
                    title = Path(source).name
                    if ink.language=="en":
                        raise ValueError(f"The source range for “{title}” exceeds the playable video.")
                    raise ValueError(f"视频「{title}」的取材范围超出了可播放画面。")
            if kind in ("video","audio"):
                item["source_duration"] = info["duration"]
                item["has_audio"] = info.get("has_audio",False)
            if aspect and kind in ("video","image"):
                item["source_aspect"] = aspect
                if collection=="effects" and old.get("w"):
                    item["h"]=old["w"]*project["width"]/project["height"]/aspect
    new["assets"] = list(dict.fromkeys(new.get("assets",())))
    for folder in new.get("asset_folders",()):
        folder["assets"] = list(dict.fromkeys(folder.get("assets",())))
    return new

