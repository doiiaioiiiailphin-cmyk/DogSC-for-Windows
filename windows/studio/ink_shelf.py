"""EditorStickerShelf. Only the folder contents participate in scrolling."""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import re
import time

from PySide6.QtCore import (QBuffer, QEvent, QFile, QIODevice, QMimeData, QPoint, QRectF, QSaveFile, Qt,
                            QTimer, QEasingCurve, QPointF, QVariantAnimation)
from PySide6.QtGui import QIcon, QImage, QImageReader, QColor, QDrag, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QAbstractButton, QApplication, QFileDialog, QGridLayout, QGraphicsOpacityEffect,
                               QLineEdit, QSizePolicy, QWidget)
from shiboken6 import isValid
from engine.ink import paint_preview
from ui_motion import continuous, reduced
from .ink_library import COMMON, FOLDERS, add_sticker, items, matches
from .measured_text import draw_line
from .theme import (button, clear, col, glyph, icon, ink, label, line, menu, row, scroll, tool, tr)
from .title_library import TitleTile, TITLE_MIME

_DAMAGED = "无法读取贴图库，已保留原文件。请检查贴图库目录。"
_BAD = "无法读取图片，请选择 PNG、JPEG、HEIC 等静态图片。"
_ANIMATED = "动态图片请从素材栏导入，贴图库只接受静态图片。"


def _save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    f = QSaveFile(str(path))
    if not f.open(QIODevice.OpenModeFlag.WriteOnly) or f.write(data) != len(data) or not f.commit():
        raise OSError(f.errorString())


class PersonalStickers:
    def __init__(self, data):
        self.root = Path(data) / "Stickers"
        self.index = self.root / "library.json"
        self.data = {"imports": [], "stars": []}
        self.error = ""
        if self.index.is_file():
            try:
                d = json.loads(self.index.read_bytes())
                if (not isinstance(d, dict) or not isinstance(d["stars"], list)
                        or not all(isinstance(key, str) for key in d["stars"])
                        or not isinstance(d["imports"], list)):
                    raise ValueError()
                valid = {}
                for entry in d["imports"]:
                    if re.fullmatch("[0-9a-f]{64}", entry["key"]) and isinstance(entry["name"], str):
                        valid.setdefault(entry["key"], entry)
                self.data = dict(imports=list(valid.values()), stars=d["stars"])
            except (OSError, ValueError, KeyError, TypeError):
                self.error = _DAMAGED

    def imports(self):
        return {"mine-"+e["key"]: dict(id="mine-"+e["key"], title=e["name"], name=e["name"],
                                        width=.22, collection="mine", tags="上传 自定义 导入 import custom",
                                        path=str(self.root / (e["key"]+".png"))) for e in self.data["imports"]}

    def update(self, **change):
        if self.error:
            raise ValueError(tr(self.error))
        nxt = self.data | change
        _save(self.index, json.dumps(nxt, ensure_ascii=False).encode("utf8"))
        self.data = nxt

    def favorite(self, key):
        before = self.data["stars"]
        self.update(stars=[v for v in before if v != key] if key in before else [key, *before])

    def remove(self, key):
        if key not in self.imports():
            return
        path = Path(self.imports()[key]["path"])
        if path.is_symlink() or self.root.is_symlink():
            raise ValueError(tr(_DAMAGED))
        before = self.data
        self.update(imports=[e for e in self.data["imports"] if "mine-"+e["key"] != key],
                    stars=[s for s in self.data["stars"] if s != key])
        if path.is_file():
            try:
                moved = QFile.supportsMoveToTrash() and QFile.moveToTrash(str(path))
                if not (moved[0] if isinstance(moved, tuple) else moved):
                    raise OSError(tr(_BAD))
            except Exception:
                self.update(**before)
                raise

    def publish(self, key, project):
        """Keep a placed asset alive even after deleting its shelf entry."""
        source = Path(self.imports()[key]["path"])
        destination = ((Path(project)/"assets") if project else self.root/"placed")/("sticker-"+source.name)
        if any(p.is_symlink() for p in (source, self.root, destination, destination.parent)):
            raise ValueError(tr(_DAMAGED))
        data = source.read_bytes()
        if "mine-"+sha256(data).hexdigest() != key:
            raise ValueError(tr(_BAD))
        if destination.exists():
            if destination.read_bytes() != data:
                raise ValueError(tr(_DAMAGED))
        else:
            _save(destination, data)
        return str(destination)

    def load(self, source):
        if self.error:
            raise ValueError(tr(self.error))
        return self.store(*self.prepare(source))

    @staticmethod
    def prepare(source):
        """The bitmap decoder, transform and PNG encoder run off the GUI thread."""
        if isinstance(source, QImage):
            image, name = source, tr("粘贴的图片")
        else:
            name = Path(source).stem
            reader = QImageReader(str(source))
            reader.setAutoTransform(True)
            if reader.imageCount() > 1:
                raise ValueError(tr(_ANIMATED))
            size = reader.size()
            if max(size.width(), size.height()) > 4096:
                reader.setScaledSize(size.scaled(4096, 4096, Qt.AspectRatioMode.KeepAspectRatio))
            image = reader.read()
            if image.isNull() and Path(source).suffix.lower() in (".heic", ".heif"):
                from engine.heif import read_heic
                image = read_heic(Path(source))
        if image.isNull():
            raise ValueError(tr(_BAD))
        if max(image.width(), image.height()) > 4096:
            image = image.scaled(4096, 4096, Qt.AspectRatioMode.KeepAspectRatio,
                                 Qt.TransformationMode.SmoothTransformation)
        output = QBuffer()
        output.open(QIODevice.OpenModeFlag.WriteOnly)
        if not image.save(output, "PNG"):
            raise ValueError(tr(_BAD))
        data = bytes(output.data())
        return name, data, sha256(data).hexdigest()

    def store(self, name, data, key):
        if self.error:
            raise ValueError(tr(self.error))
        file = self.root / (key + ".png")
        if file.is_symlink() or self.root.is_symlink():
            raise ValueError(tr(_DAMAGED))
        if not file.is_file() or file.read_bytes() != data:
            _save(file, data)
        if "mine-"+key not in self.imports():
            self.update(imports=[dict(key=key, name=name), *self.data["imports"]])
        return "mine-"+key


class Preview:
    """One hover animation per entry; no idle frame timer."""
    def init_preview(self):
        self.clock = QTimer(self, interval=16)
        self.clock.setTimerType(Qt.TimerType.PreciseTimer)
        self.clock.timeout.connect(self._tick)
        self.progress = 1.

    def play(self, design):
        self.interval = design.get("motion", {}).get("duration", 0.)
        if not reduced() and self.interval > 0:
            self.origin = time.monotonic()
            self.clock.start()
            self._tick()

    def _tick(self):
        self.progress = min(1., (time.monotonic() - self.origin)/self.interval)
        if self.progress >= 1.:
            self.clock.stop()
        self.update()

    def stop(self):
        self.clock.stop()
        self.progress = 1.
        self.update()


def _art(p, rect, item, progress=1.):
    if "design" in item:
        paint_preview(p, rect, item["design"], item["width"], progress)
    else:
        if "thumb" not in item:
            reader = QImageReader(item["path"])
            reader.setScaledSize(reader.size().scaled(192, 192, Qt.AspectRatioMode.KeepAspectRatio))
            item["thumb"] = reader.read()
        image = item["thumb"]
        if image.isNull():
            glyph(p, "warning", rect, ink.secondary)
        else:
            scale = min(rect.width()/image.width(), rect.height()/image.height())
            dest = QRectF(0, 0, image.width()*scale, image.height()*scale)
            dest.moveCenter(rect.center())
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            p.drawImage(dest, image)


class StickerTile(TitleTile, Preview):
    """Use the same trusted, local drag source contract as TitleTile."""
    def __init__(self, shelf, item, height, small=False):
        QAbstractButton.__init__(self)
        self.shelf, self.item, self.small = shelf, item, small
        self.down_point = None
        self.hot = False
        self.key = item["id"]
        self.setAccessibleName(item["title"])
        self.setToolTip(item["title"]+" · "+tr("点按添加，或拖到画布、时间线"))
        self.setProperty("accessibilityIdentifier", "editor.stickers."+("common." if small else "item.")+self.key)
        self.setFixedHeight(height)
        self.setMinimumWidth(16)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.star = tool("star", "添加到收藏", self.favorite, 19, 12)
        self.star.setParent(self)
        self.star.setStyleSheet(f"QToolButton{{background:{ink.raised};border:0;padding:0;border-radius:9px;}}")
        self.sync()
        self.init_preview()
        self.clicked.connect(self.add)

    def sync(self):
        self.starred = self.key in self.shelf.personal.data["stars"]
        self.star.setIcon(icon("starFilled" if self.starred else "star", 12, ink.focus if self.starred else ink.body))
        self.star.setToolTip(tr("取消收藏" if self.starred else "添加到收藏"))
        self.star.setAccessibleName(self.star.toolTip())
        self.star.setVisible(self.hot or self.starred and not self.small)

    def spec(self):
        return {"stickerID": self.key}

    def favorite(self):
        self.shelf.favorite(self.key)

    def add(self):
        self.shelf.search.clearFocus()
        add_sticker(self.window(), self.key)

    def contextMenuEvent(self, ev):
        actions = [("添加到时间线", self.add), (self.star.toolTip(), self.favorite)]
        if self.item["collection"] == "mine":
            actions.extend([None, ("从我的贴图移除", lambda: self.shelf.remove(self.key))])
        menu(self, actions, ev.globalPos())

    def resizeEvent(self, ev):
        self.star.move(self.width()-21, 2)

    def enterEvent(self, ev):
        self.hot = True
        self.play(self.item.get("design", {}))
        self.sync()
        self.update()

    def leaveEvent(self, ev):
        self.hot = False
        self.stop()
        self.sync()

    def hideEvent(self, ev):
        self.hot = False
        self.stop()

    def mouseMoveEvent(self, event):
        if self.down_point is None or not event.buttons() & Qt.MouseButton.LeftButton:
            return
        if (event.pos()-self.down_point).manhattanLength() < QApplication.startDragDistance():
            return
        self.down_point = None
        self.setDown(False)
        drag = QDrag(self)
        payload = QMimeData()
        payload.setData(TITLE_MIME, self.key.encode("ascii"))
        drag.setMimeData(payload)
        pixmap = QPixmap(96, 70)
        pixmap.fill(Qt.GlobalColor.transparent)
        with QPainter(pixmap) as p:
            _art(p, QRectF(pixmap.rect()), self.item)
        drag.setPixmap(pixmap)
        drag.setHotSpot(QPoint(48, 35))
        drag.exec(Qt.DropAction.CopyAction)

    def paintEvent(self, ev):
        w, h = self.width(), self.height()
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            shape = continuous(QRectF(0, 0, w, h), 8)
            p.fillPath(shape, QColor(ink.selection if self.hot else ink.control))
            if self.hot:
                p.strokePath(continuous(QRectF(0, 0, w, h), 8, 1), QPen(QColor(ink.action), 1.25))
            if "design" in self.item:
                _art(p, QRectF(w*.08, 2.5 if self.small else 1, w*.84, h-(5 if self.small else 22)),
                     self.item, self.progress)
                if not self.small:
                    p.setPen(QColor(ink.focus if self.hot else ink.secondary))
                    draw_line(p, QRectF(1, h-20, w-2, 16), tr(self.item["styleName"]), 11, 400,
                              Qt.AlignmentFlag.AlignHCenter)
            else:
                _art(p, QRectF(w*.18, h*.12, w*.64, h*.76), self.item)


class ShelfFolder(QAbstractButton):
    def __init__(self, shelf, key, samples, height):
        super().__init__()
        self.shelf, self.key, self.samples = shelf, key, samples[:3]
        self.setAccessibleName(tr(FOLDERS[key]))
        self.setAccessibleDescription(tr("已展开" if self.active else "已收起"))
        self.setProperty("accessibilityIdentifier", "editor.stickers.folder."+key)
        self.setFixedHeight(height)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clicked.connect(lambda: shelf.toggle(key))

    @property
    def active(self):
        return self.key == self.shelf.expanded

    def paintEvent(self, ev):
        w, h = self.width(), self.height()
        y = h/2
        tone = ink.focus if self.active else ink.title
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            fill = ink.selection if self.active else ink.divider if self.underMouse() else ink.control
            p.fillPath(continuous(QRectF(0, 0, w, h), 9), QColor(fill))
            glyph(p, "folder", QRectF(12, y-8.5, 17, 17), ink.focus if self.active else ink.body)
            p.setPen(QColor(tone))
            sample_width = max(0, min(105, w-133))
            draw_line(p, QRectF(38, 0, w-38-44-sample_width, h), self.accessibleName(), 12.5, 600,
                      Qt.AlignmentFlag.AlignLeft, minimum_scale=.88)
            x = w-35-sample_width/2
            if self.samples:
                count = min(len(self.samples), int((sample_width+6)//37))
                for i, item in enumerate(self.samples[:count]):
                    cx = x+(i-(count-1)/2)*37
                    _art(p, QRectF(cx-15.5, y-14.5, 31, 29), item)
            elif self.key == "demo" and sample_width >= 38:
                glyph(p, "regionBlur", QRectF(x-19, y-8, 16, 16), ink.secondary)
                glyph(p, "spotlight", QRectF(x+3, y-8, 16, 16), ink.secondary)
            elif sample_width >= 19:
                glyph(p, "photoAdd", QRectF(x-9.5, y-9.5, 19, 19), ink.secondary)
            p.translate(w-19, y)
            p.rotate(90*self.shelf.amounts.get(self.key, 0))
            glyph(p, "chevron", QRectF(-7, -7, 14, 14), ink.focus if self.active else ink.secondary)



class InkShelf(QWidget):
    def __init__(self, ui):
        super().__init__()
        self.ui = ui
        self.personal = PersonalStickers(ui.host.data)
        self.builtin = items()
        self.expanded = None
        self.only = False
        self.sizes = None
        self.anim = QVariantAnimation(self)
        self.anim.setDuration(215)
        curve = QEasingCurve(QEasingCurve.Type.BezierSpline)
        curve.addCubicBezierSegment(QPointF(.22, .8), QPointF(.22, 1), QPointF(1, 1))
        self.anim.setEasingCurve(curve)
        self.anim.setStartValue(0.)
        self.anim.setEndValue(1.)
        self.anim.valueChanged.connect(self.phase)
        self.anim.finished.connect(self.reveal)
        self.scroll_anim = QVariantAnimation(self)
        self.scroll_anim.setDuration(215)
        self.scroll_anim.setEasingCurve(curve)
        self.busy = False
        self.job = None
        self.destroyed.connect(self.cancel_import)
        self.amounts, self.start, self.folders = {}, {}, {}
        self.setAcceptDrops(True)
        layout = col(self, (12, 14, 12, 0))
        top = row(gap=8)
        self.field = QWidget()
        self.field.setObjectName("inkSearch")
        self.field.setFixedHeight(32)
        search_row = row(self.field, (9, 0, 9, 0), 6)
        self.search = QLineEdit()
        self.search.setProperty("accessibilityIdentifier", "editor.stickers.search")
        self.search.setStyleSheet(f"QLineEdit,QLineEdit:focus{{background:transparent;border:none;"
                                  f"font-size:12px;padding:0;min-height:0;color:{ink.title};}}")
        self.search.setMinimumWidth(0)
        self.search.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.search.installEventFilter(self)
        self.search.textChanged.connect(self.rebuild)
        self.border(False)
        lens = tool("search", "搜索贴图", self.search.setFocus, 17, 15, ink.body)
        lens.setToolTip(tr("搜索贴图")+"  Ctrl+F")
        self.close_search = tool("clear", "清除搜索", self.search.clear, 19, 14, ink.secondary)
        for toggle in (lens, self.close_search):
            toggle.setStyleSheet("QToolButton{background:transparent;border:0;padding:0}")
        search_row.addWidget(lens)
        search_row.addWidget(self.search, 1)
        search_row.addWidget(self.close_search)
        top.addWidget(self.field, 1)
        action = self.action = button("导入", self.choose, "photoAdd", size=16)
        action.setFixedHeight(32)
        action.setProperty("accessibilityIdentifier", "editor.stickers.import")
        action.setStyleSheet(f"QPushButton{{font-size:12px;padding:0 11px;background:{ink.control};border:0;"
                             f"border-radius:9px;}} QPushButton:hover{{background:{ink.hover};}}")
        action.setToolTip(tr("导入到「我的贴图」"))
        action.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        action.customContextMenuRequested.connect(lambda pos: menu(action, [
            ("导入贴图…", self.choose), ("粘贴图片", self.paste)], action.mapToGlobal(pos)))
        from .assistant_setup import ActivityRing
        self.spinner = ActivityRing(16, parent=action)
        self.spinner.move(11, 8)
        self.spinner.hide()
        top.addWidget(action)
        layout.addLayout(top)
        self.notice = QWidget()
        issue = row(self.notice, (0, 9, 0, 0), 3)
        self.status = label("")
        self.status.setWordWrap(True)
        self.status.setStyleSheet(f"font-size:11px;color:{ink.body};")
        self.dismiss = tool("close", "关闭", lambda: self.error(""), 19, 13, ink.body)
        issue.addWidget(self.status, 1)
        issue.addWidget(self.dismiss)
        layout.addWidget(self.notice)
        self.header = row(gap=3)
        self.caption = label("")
        self.caption.setStyleSheet(f"color:{ink.title};font-size:12px;font-weight:600;")
        self.header.addWidget(self.caption, 1)
        self.starred = button("我的收藏", self.filter_starred)
        self.starred.setProperty("accessibilityIdentifier", "editor.stickers.favorites")
        self.starred.setFixedHeight(20)
        self.header.addWidget(self.starred)
        layout.addLayout(self.header)
        self.common = QWidget()
        common = row(self.common, gap=6)
        for key in COMMON:
            common.addWidget(StickerTile(self, self.builtin[key], 43, True), 1)
        layout.addWidget(self.common)
        self.divider = QWidget()
        band = col(self.divider)
        band.addWidget(line())
        layout.addWidget(self.divider)
        self.content = QWidget()
        self.content.setMinimumWidth(0)
        self.body = col(self.content)
        self.scroll = scroll(self.content)
        self.scroll_anim.valueChanged.connect(self.scroll.verticalScrollBar().setValue)
        for pane in (self.scroll, self.scroll.viewport(), self.content):
            pane.setAutoFillBackground(False)
            pane.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        layout.addWidget(self.scroll, 1)
        canvas = getattr(getattr(ui.window(), "monitor", None), "canvas", None)
        self.canvas = canvas
        if canvas is not None:
            canvas.setAcceptDrops(True)
            canvas.installEventFilter(self)
        self.error(self.personal.error)
        self.resize_rows()

    def border(self, focus):
        self.field.setStyleSheet(f"QWidget#inkSearch{{background:{ink.control};border-radius:9px;"
                                 f"border:1px solid {ink.action if focus else 'transparent'};}}")

    def eventFilter(self, obj, event):
        if obj is self.search:
            if event.type() in (QEvent.Type.FocusIn, QEvent.Type.FocusOut):
                self.border(event.type() == QEvent.Type.FocusIn)
            elif event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
                if self.search.text():
                    self.search.clear()
                else:
                    self.search.clearFocus()
                return True
        elif (obj is getattr(self, "canvas", None) and event.type() in
              (QEvent.Type.DragEnter, QEvent.Type.DragMove, QEvent.Type.Drop)
              and isinstance(event.source(), StickerTile)):
            if obj.crop is not None:
                event.ignore()
                return True
            x, y = obj.norm(event.position())
            if event.type() == QEvent.Type.Drop:
                add_sticker(self.window(), event.source().key, x=max(0, min(1, x)), y=max(0, min(1, y)))
            event.acceptProposedAction()
            return True
        return False

    def resizeEvent(self, event):
        self.resize_rows()

    def resize_rows(self):
        h = self.height()
        sizes = (h < 650, h < 380, max(44, min(55, (h-225)//9)))
        if sizes != self.sizes:
            self.sizes = sizes
            self.rebuild()

    def filter_starred(self):
        self.search.clearFocus()
        self.only = not self.only
        self.search.clear()
        self.rebuild()

    def favorite(self, key):
        try:
            self.personal.favorite(key)
        except (OSError, ValueError) as exc:
            self.error(str(exc))
        if self.only:
            self.rebuild()
        else:
            for tile in self.findChildren(StickerTile):
                if tile.key == key:
                    tile.sync()

    def remove(self, key):
        try:
            self.personal.remove(key)
        except (OSError, ValueError) as exc:
            self.error(str(exc))
        self.rebuild()

    def error(self, text):
        message = text or self.personal.error
        self.status.setText(tr(message) if message else "")
        self.notice.setVisible(bool(message))
        self.dismiss.setVisible(bool(text) and text != self.personal.error)

    def choose(self):
        if self.busy:
            return
        paths, _ = QFileDialog.getOpenFileNames(self, tr("导入贴图…"), "",
                                                 tr("图片")+" (*.png *.jpg *.jpeg *.heic *.bmp *.webp *.avif *.tif *.tiff *.gif)")
        if paths:
            self.load(paths)

    def paste(self):
        mime = QApplication.clipboard().mimeData()
        if mime and (mime.hasImage() or mime.hasUrls()):
            self.read_mime(mime)
        else:
            self.error("剪贴板中没有可用的图片。")

    def load(self, sources):
        if self.busy or not sources:
            return
        from .jobs import Job
        queue = iter(sources)
        self.busy = True
        self.error("")
        self.action.setEnabled(False)
        blank = QPixmap(16, 16)
        blank.fill(Qt.GlobalColor.transparent)
        self.action.setIcon(QIcon(blank))
        self.spinner.show()
        added = False

        def delivered(result=None, error=None):
            nonlocal added
            if not isValid(self) or not self.busy:
                return
            if result:
                try:
                    self.personal.store(*result)
                    added = True
                except (OSError, ValueError) as exc:
                    error = exc
            if error:
                self.error(str(error))
            source = next(queue, None)
            if source is not None:
                self.job = Job(lambda progress, cancel: None if cancel() else PersonalStickers.prepare(source),
                               delivered, lambda exc: delivered(error=exc))
                return
            self.job = None
            self.busy = False
            self.spinner.hide()
            self.action.setIcon(icon("photoAdd", 16))
            self.action.setEnabled(True)
            if added:
                self.only, self.expanded = False, "mine"
                self.search.clear()
                self.rebuild()
                self.reveal()
        delivered()

    def cancel_import(self):
        self.busy = False
        if self.job is not None:
            self.job.cancel()

    def read_mime(self, mime):
        files = [u.toLocalFile() for u in mime.urls() if u.isLocalFile()]
        if files:
            self.load(files)
        elif mime.hasImage():
            self.load([QImage(mime.imageData())])

    def dragEnterEvent(self, ev):
        if not self.busy and (any(u.isLocalFile() for u in ev.mimeData().urls()) or ev.mimeData().hasImage()):
            ev.acceptProposedAction()

    def dropEvent(self, ev):
        self.read_mime(ev.mimeData())
        ev.acceptProposedAction()

    def toggle(self, key):
        self.search.clearFocus()
        self.anim.stop()
        self.scroll_anim.stop()
        self.start = self.amounts.copy()
        self.expanded = None if self.expanded == key else key
        if reduced():
            self.phase(1.)
            self.reveal()
        else:
            self.anim.start()

    def phase(self, t):
        for key, (head, block, h) in self.folders.items():
            old = self.start.get(key, 0.)
            new = float(self.expanded == key)
            amount = self.amounts[key] = old+(new-old)*t
            head.setAccessibleDescription(tr("已展开" if head.active else "已收起"))
            head.update()
            block.setFixedHeight(round(h*amount))
            block.setVisible(amount > 0.)
            block.fade.setEnabled(0. < amount < 1.)
            block.fade.setOpacity(amount)

    def reveal(self):
        if self.expanded in self.folders:
            def show():
                if self.expanded in self.folders:
                    bar = self.scroll.verticalScrollBar()
                    target = min(bar.maximum(), self.folders[self.expanded][0].y())
                    if reduced():
                        bar.setValue(target)
                    elif bar.value() != target:
                        self.scroll_anim.stop()
                        self.scroll_anim.setStartValue(bar.value())
                        self.scroll_anim.setEndValue(target)
                        self.scroll_anim.start()
            QTimer.singleShot(0, self, show)

    def rebuild(self):
        short, compact, height = self.sizes
        self.anim.stop()
        self.scroll_anim.stop()
        self.folders.clear()
        clear(self.body)
        phrase = self.search.text().strip()
        filtered = self.only or bool(phrase)
        self.close_search.setVisible(bool(self.search.text()))
        self.search.setPlaceholderText(tr("搜索收藏" if self.only else "搜索贴图"))
        self.caption.setText(tr("我的收藏" if self.only else "搜索结果" if phrase else "分类" if compact else "常用标注"))
        self.starred.setText(tr("全部贴图" if self.only else "我的收藏"))
        tone = ink.focus if self.only else ink.body
        self.starred.setIcon(icon("chevronLeft" if self.only else "star", 14, tone))
        self.starred.setStyleSheet(f"QPushButton{{padding:0;border:none;background:transparent;font-size:12px;color:{tone};}}")
        self.header.setContentsMargins(0, 10 if short else 13, 0, 9 if not filtered and not compact else 0)
        self.common.setVisible(not filtered and not compact)
        for tile in self.common.findChildren(StickerTile):
            tile.setFixedHeight(40 if short else 43)
            tile.sync()
        self.divider.layout().setContentsMargins(0, 11 if short else 15, 0, 11 if short else 13)
        records = self.builtin | self.personal.imports()
        if filtered:
            source = self.personal.data["stars"] if self.only else list(records)
            found = [records[k] for k in source if k in records and matches(records[k], phrase)]
            if found:
                self.grid(self.body, found)
            else:
                self.empty(self.body, "没有匹配的贴图" if phrase else "暂无收藏",
                           "试试其他名称或分类" if phrase else "点贴图上的星标即可收藏", "star" if self.only else "search")
        else:
            for i, (key, name) in enumerate(FOLDERS.items()):
                rows = [e for e in records.values() if e["collection"] == key]
                if i:
                    self.body.addSpacing(6)
                folder = ShelfFolder(self, key, rows, height)
                self.body.addWidget(folder)
                clip = QWidget()
                clip.fade = QGraphicsOpacityEffect(clip)
                clip.setGraphicsEffect(clip.fade)
                clip.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
                content = QWidget(clip)
                inner = col(content, (0, 7, 0, 5), 7)
                if key == "demo":
                    actions = row(gap=6)
                    for action, title, image in (("blur", "柔化", "regionBlur"), ("spotlight", "突出", "spotlight")):
                        b = button(title, lambda a=action: self.ui.action.emit(a), image, size=15)
                        b.setFixedHeight(32)
                        b.setStyleSheet(f"QPushButton{{border:0;color:{ink.focus};background:{ink.control};border-radius:8px;}}")
                        actions.addWidget(b, 1)
                    inner.addLayout(actions)
                if rows:
                    self.grid(inner, rows)
                elif key == "mine":
                    self.empty(inner, "我的贴图", "把图片拖到这里，所有项目都可以使用", "photoAdd")
                    choose = row(gap=18)
                    choose.addStretch()
                    for title, callback in (("选择图片", self.choose), ("粘贴图片", self.paste)):
                        b = button(title, callback)
                        b.setStyleSheet(f"QPushButton{{padding:0;border:0;background:transparent;color:{ink.focus};}}")
                        choose.addWidget(b)
                    choose.addStretch()
                    inner.addLayout(choose)
                h = inner.sizeHint().height()
                content.setFixedHeight(h)
                clip.resizeEvent = lambda event, c=content: c.resize(event.size().width(), c.height())
                self.folders[key] = (folder, clip, h)
                self.body.addWidget(clip)
            self.phase(1.)
        self.body.addStretch(1)
        self.scroll.verticalScrollBar().setValue(0)
        if not filtered and self.expanded:
            self.reveal()

    def empty(self, parent, title, hint, name):
        block = QWidget()
        stack = col(block, (0, 18, 0, 7), 6)
        for i, text in enumerate(("", title, hint)):
            lab = label(text)
            if not i:
                lab.setPixmap(icon(name, 24, ink.mark).pixmap(24, 24))
            lab.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lab.setWordWrap(True)
            lab.setStyleSheet(f"font-size:{11 if i == 2 else 12}px;color:{ink.secondary}")
            stack.addWidget(lab)
        parent.addWidget(block)

    def grid(self, parent, records):
        grid = QGridLayout()
        grid.setSpacing(6)
        grid.setContentsMargins(0, 0, 0, 3)
        columns = 3 if any("design" in item for item in records) else 4
        for column in range(columns):
            grid.setColumnStretch(column, 1)
        for i, item in enumerate(records):
            h = (49 if self.sizes[0] else 55) + (24 if "design" in item else 0)
            grid.addWidget(StickerTile(self, item, h), i//columns, i%columns)
        parent.addLayout(grid)
