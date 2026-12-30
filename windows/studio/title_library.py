"""TitleCard tiles and timed items shared by EditorClipShelf pages."""
from __future__ import annotations
from functools import lru_cache
import json
from pathlib import Path
from PySide6.QtCore import QMimeData, Qt,QRectF,QSize
from PySide6.QtGui import QPainter,QColor,QDrag,QImage
from PySide6.QtWidgets import QAbstractButton,QGridLayout,QSizePolicy,QApplication,QWidget,QLabel,QLayout
from ui_motion import continuous
from .button_surfaces import install
from .measured_text import draw_line
from .measurements import data
from .media_catalog import clip_name
from .theme import ink,tr,font,button,label,line,col,row,scroll,panel,glyph,icon

FACES={"bold":"醒目","spaced":"疏排","chapter":"章节","serif":"衬线"}
SAMPLES={"bold":"STUDIO","spaced":"片名","chapter":"01  /  开场","serif":"尾声"}
TITLE_MIME="application/x-dogsc-title-card"


def transport_time(value):
    hundredths = int(max(0., value) * 100)
    return f"{hundredths // 6000:02}:{hundredths // 100 % 60:02}.{hundredths % 100:02}"


@lru_cache(maxsize=64)
def native_art(filename):
    return QImage(str(Path(__file__).resolve().parent / "title_assets" / filename))


@lru_cache(maxsize=1)
def _preview_table():
    index = Path(__file__).resolve().parent / "title_assets" / "previews.json"
    return json.loads(index.read_bytes())["previews"]


def card_spec(face,text,length):
    return dict(face=face,text=text,x=.5,y=.5,w=.34 if face=="chapter" else .43,rotation=0.,opacity=1.,
                color="#FFFFFF",radius=0.,border=0.,shadow=.34,shadow_radius=9.,shadow_x=0.,shadow_y=3.,
                animation="fade",animation_curve="swift",enter_duration=min(.21,length/4),
                exit_duration=min(.16,length/4),backdrop_blur=0.)


class TitleTile(QAbstractButton):
    def __init__(self,ui,face):
        super().__init__()
        self.ui=ui
        self.face=face
        self.down_point=None
        self.setText(tr(SAMPLES[face]))
        self.setProperty("accessibilityIdentifier","editor.title.sample."+face)
        self.setToolTip(tr("点按添加标题，或拖到时间线"))
        self.setAccessibleName(tr("添加标题")+" "+tr(FACES[face]))
        self.setFixedHeight(54)
        self.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.clicked.connect(lambda:self.ui.createTitle.emit(self.spec()))
        install(self,"toolbarWide")

    def spec(self):
        return {"face":self.face,"text":self.text()}

    def sizeHint(self):return QSize(110,54)

    def mousePressEvent(self,event):
        self.down_point=event.pos() if event.button()==Qt.MouseButton.LeftButton else None
        super().mousePressEvent(event)

    def mouseMoveEvent(self,event):
        if self.down_point is None or not event.buttons() & Qt.MouseButton.LeftButton:return
        if (event.pos()-self.down_point).manhattanLength()<QApplication.startDragDistance():return
        self.down_point=None
        self.setDown(False)
        drag=QDrag(self)
        data=QMimeData()
        data.setData(TITLE_MIME,self.face.encode("ascii"))
        drag.setMimeData(data)
        drag.setPixmap(self.grab())
        drag.setHotSpot(event.pos())
        drag.exec(Qt.DropAction.CopyAction)

    def paintEvent(self, event):
        # TitleSample is a fixed original preview. Keep its lettering and
        # transparent outside corners, including in the drag pixmap.
        width = self.width()
        scale = 2 if self.devicePixelRatioF() > 1 else 1
        mode = "dark" if ink.dark else "light"
        columns = _preview_table().get(f"{ink.language}-{mode}-{self.face}-{scale}")
        if not columns:
            return
        # SwiftUI rounds the two columns from a shared centre gap. In an
        # odd-width grid Qt gives the extra pixel to column one. Keep the
        # original sample width and clip the excess on the second tile.
        right_column = self.face in ("spaced", "serif")
        total = self.parentWidget().width() - 24 - 7
        bleed = int(right_column and total == width * 2 + 1)
        native_width = min(columns, key=lambda w: abs(int(w) - width - bleed))
        image = native_art(columns[native_width] + ".png")
        if image.isNull():
            return
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            p.drawImage(QRectF(-bleed, 0, width + bleed, self.height()), image)


class ClipButton(QAbstractButton):
    def __init__(self,ui,key):
        super().__init__()
        self.ui=ui
        self.key=key
        self.setFixedHeight(48)
        self.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clicked.connect(self.inspect)
        install(self,"toolbarWide")

    def inspect(self):
        w=self.ui.window()
        e=self.ui.doc.lookup(self.key)
        if e:
            from .clip_placement import reveal_tracks, show_tracks
            if self.ui.sounds is not None:
                self.ui.sounds.stop()
            w.monitor.pause()
            if self.ui.doc.data.get("hidden"):
                with self.ui.doc.edit("轨道"):
                    show_tracks(self.ui.doc.data, [e])
            reveal_tracks(w.timeline, [e])
            self.ui.doc.choose(e)
            w.monitor.seek(e["start"])
            w.timeline.ensure_visible()
            w.changed_selection()

    def sync(self,e):
        kind=e["type"]
        self.title=clip_name(self.ui.doc.data,e)
        self.g={
            "text":"text", "image":"image", "motion":"sparkle",
            "blur":"regionBlur", "spotlight":"spotlight", "video":"film",
            "audio":"speakerOff" if e.get("muted") else "waveform",
        }[kind]
        self.timestamp=transport_time(e["start"])+f'    {e["duration"]:.1f}s'
        self.setAccessibleName(self.title+("、" if ink.language!="en" else ", ")+self.timestamp)
        self.setToolTip(self.title)
        self.update()

    def paintEvent(self,event):
        p=QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        selected=self.ui.doc.selection==[self.key]
        colors=data()["colors"]["dark" if ink.dark else "light"]
        if selected:
            p.fillPath(continuous(QRectF(self.rect()),10),QColor.fromRgbF(*colors["selection"]))
        well=QColor(ink.raised) if selected else QColor.fromRgbF(*colors["controlWell"])
        p.fillPath(continuous(QRectF(7,10,28,28),8),well)
        glyph(p,self.g,QRectF(12.5,15.5,17,17),ink.focus if selected else ink.body)
        p.setFont(font(12,True))
        p.setPen(QColor(ink.focus if selected else ink.title))
        available=max(1,self.width()-52)
        draw_line(p,QRectF(45,7,available,17),
                  p.fontMetrics().elidedText(self.title,Qt.TextElideMode.ElideMiddle,available),12,500)
        p.setPen(QColor(ink.secondary))
        draw_line(p,QRectF(45,26,available,13),self.timestamp,10.5,500,mono=True)
        p.end()


class ClipList(QWidget):
    def __init__(self,ui,audio=False):
        super().__init__()
        self.ui=ui
        self.types=("audio",) if audio else ("text","image","motion","video","blur","spotlight")
        self.rows={}
        self.box=col(self,gap=3)
        # QScrollArea can otherwise retain the previous list height while
        # the timeline gains tracks. Let the viewport scroll, never compress
        # the 48pt buttons into overlapping rows.
        self.box.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        self.box.addWidget(line())
        h=row(margin=(5,9,5,9))
        heading=label("时间线上的音频" if audio else "时间线","small")
        heading.setFixedHeight(14)
        h.addWidget(heading,1)
        self.count=label("","small")
        self.count.setFixedHeight(14)
        h.addWidget(self.count)
        self.box.addLayout(h)
        self.sync()

    def sync(self):
        # EditorClipShelf collects sticker, animation, mosaic and video
        # arrays in this order and sorts stably by their start times.
        ranks={"text":0,"image":0,"motion":1,"spotlight":2,"blur":2,"video":3,"audio":0}
        entries=sorted((e for e in self.ui.doc.data["effects"] if e["type"] in self.types),
                       key=lambda e: (e["start"],ranks[e["type"]]))
        self.setVisible(bool(entries))
        self.count.setText(str(len(entries)))
        if list(self.rows)!=[e["id"] for e in entries]:
            old=self.rows
            self.rows={}
            for n,e in enumerate(entries):
                k=e["id"]
                w=old.pop(k,None) or ClipButton(self.ui,k)
                self.rows[k]=w
                self.box.insertWidget(n+2,w)
            for w in old.values():
                self.box.removeWidget(w)
                w.hide()
                w.deleteLater()
            self.box.invalidate()
            self.updateGeometry()
        for e in entries:self.rows[e["id"]].sync(e)


def tool_row(text,name,fn):
    b=button(text,fn)
    b.setProperty("glyph",name)
    mark=QLabel(b)
    mark.setPixmap(icon(name,16,ink.body).pixmap(16,16))
    mark.setGeometry(10,9,16,16)
    mark.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    b.setFixedHeight(34)
    fill="#1E1E1E" if ink.dark else "#F2F2F2"
    b.setStyleSheet('QPushButton{text-align:left;padding:0 4px 0 35px;border-radius:9px;background:'+fill+
                    ';font-size:12px;font-weight:600;}')
    return install(b,"toolbarWide")


def build_titles(ui):
    content=panel()
    body=col(content,(12,14,12,14),0)
    body.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
    body.addWidget(tool_row("添加标题","text",lambda:ui.createTitle.emit(dict(text=tr("输入标题"),face="bold"))))
    body.addSpacing(16)
    grid=QGridLayout()
    grid.setSpacing(7)
    grid.setContentsMargins(0,0,0,0)
    for i,face in enumerate(FACES):
        grid.addWidget(TitleTile(ui,face),i//2,i%2)
    body.addLayout(grid)
    body.addSpacing(16)
    body.addWidget(tool_row("添加贴图","photoAdd",lambda:ui.action.emit("insert_sticker")))
    body.addSpacing(11)
    body.addWidget(tool_row("柔化或突出","spotlight",lambda:ui.action.emit("blur")))
    body.addSpacing(11)
    ui.clips=ClipList(ui)
    body.addWidget(ui.clips)
    body.addStretch()
    view=scroll(content)
    view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    ui.body.addWidget(view,1)


