"""The media bin. Source ranges never modify file duration or the project clock."""
from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
import os
import hashlib
from pathlib import Path
import math
from time import monotonic
import uuid

from PySide6.QtCore import Qt, Signal, QMimeData, QUrl, QRectF, QSize, QPointF, QLockFile, QItemSelectionModel
from PySide6.QtGui import QPainter, QColor, QDrag, QPen, QFontMetrics
from PySide6.QtWidgets import (QApplication, QListWidget, QListView, QAbstractItemView, QStyledItemDelegate,
    QStyle, QLabel, QLineEdit)
from PySide6.QtMultimedia import QMediaPlayer, QAudioOutput
from ui_motion import continuous, reduced

from .asset_chrome import CardStates, between, card_shadow, tone
from .document import clamp
from .measured_text import draw_line, _run
from .theme import ink, glyph, font, tr
from . import media, storage, recordings
from .media_catalog import add_asset as add_asset, folder_title as folder_title, move_assets

PATH = Qt.ItemDataRole.UserRole
CLASS = int(PATH)+1
DURATION = int(PATH)+2
FOLDER = int(PATH)+3
MISSING = int(PATH)+4
TYPES = {"":"全部","recording":"录制","video":"视频","image":"图片","audio":"音频","animation":"动效"}
ICON = {"recording":"film","video":"film","image":"image","audio":"waveform","animation":"sparkle","folder":"folder"}
CENTER = Qt.AlignmentFlag.AlignCenter
LEFT = Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft


def selected_range(duration, span, side, proposed, fps=30.):
    start, end = span or (0.,duration)
    unit = min(duration, .05)
    if side=="left":
        start = clamp(proposed,0.,end-unit)
    else:
        end = clamp(proposed,start+unit,duration)
    return (start,end)


def short_time(seconds):
    if not math.isfinite(seconds) or seconds<0 or seconds>=2**31-1:
        return "–:––"
    t=math.floor(seconds+.5)
    return (f"{t//3600}:{(t//60)%60:02}:{t%60:02}" if t>=3600 else f"{t//60:02}:{t%60:02}")


class AssetStore:
    """The user's shared favorites are copies, never files removed at the source."""
    def __init__(self,root):
        self.root=Path(root).resolve()
        self.file=self.root/"dogsc-library.json"

    def load(self):
        if not self.file.exists():
            return {"version":1,"assets":[],"asset_folders":[]}
        if self.file.resolve().parent!=self.root:
            raise ValueError("素材库路径无效。")
        raw=storage._read(self.file)
        if raw.get("version")!=1 or any(
                not isinstance(raw.get(key,{}),dict) for key in ("sources","owned","asset_info")):
            raise ValueError("素材库版本不兼容。")
        def absolute(s):
            return storage.safe_child(self.root,s)
        raw["assets"]=[absolute(s) for s in raw.get("assets",())]
        for f in raw.setdefault("asset_folders",[]):
            f["assets"]=[absolute(s) for s in f.get("assets",())]
        return raw

    @staticmethod
    def _identity(path):
        # Store an opaque source key, never a second local path in the manifest.
        return hashlib.sha256(os.path.normcase(os.path.abspath(path)).encode("utf-8")).hexdigest()

    def favorites(self,library,paths):
        owned={Path(p).name:p for p in library.get("assets",())}
        current=set(owned.values())
        names=library.get("sources") or {}
        if not isinstance(names,dict):
            names={}
        result={}
        for path in paths:
            if path in current:
                result[path]=path
            elif (name:=names.get(self._identity(path))) and isinstance(name,str) and name in owned:
                result[path]=owned[name]
        return result

    @contextmanager
    def edit(self):
        self.root.mkdir(exist_ok=True, parents=True)
        lock=QLockFile(str(self.root/".dogsc-library.lock"))
        if not lock.tryLock(2500):
            raise OSError("素材库正在使用中。")
        try:
            data=self.load()
            yield data
            if "sources" in data:
                available={Path(x).name for x in data["assets"]}
                # Favorite videos may still be linked from closed projects.
                # Keep the source mapping but never show a removed favorite.
                available.update(name for name in data.get("owned") or {} if Path(name).suffix.lower() in media.VIDEO)
                data["sources"]={k:v for k,v in data["sources"].items() if isinstance(v,str) and v in available}
            obj=deepcopy(data)
            def relative(s):
                return Path(s).resolve().relative_to(self.root).as_posix()
            obj["assets"]=[relative(s) for s in obj["assets"]]
            for f in obj["asset_folders"]:
                f["assets"]=[relative(s) for s in f.get("assets",())]
            storage.write_json(self.file,obj)
        finally:
            lock.unlock()

    def add(self,paths,folder=None,progress=lambda _:None,cancel=lambda:False):
        staged=[]
        selected=[]
        try:
            with self.edit() as data:
                from .library_removal import register_copy,retained_video
                candidates=[(p,retained_video(self,data,p)) for p in paths]
                size=sum(Path(p).stat().st_size for p,retained in candidates if retained is None)
                done=0
                store=self.root/"Media"
                store.mkdir(exist_ok=True)
                if store.resolve().parent!=self.root:
                    raise ValueError("素材库路径无效。")
                for name,retained in candidates:
                    recordings.cancelled(cancel)
                    if retained is not None:
                        if str(retained) not in data["assets"]:
                            data["assets"].append(str(retained))
                        selected.append(str(retained))
                        continue
                    origin=Path(name).resolve(strict=True)
                    if not origin.is_file() or origin.suffix.lower() not in (media.VIDEO|media.AUDIO|media.IMAGE|media.MOTION):
                        raise ValueError("不支持的素材格式。")
                    packed=None
                    if origin.suffix.lower() in media.MOTION:
                        from motion.local_assets import bundle
                        packed=bundle(Path(name),cancel)
                        if packed is not None:
                            size+=len(packed)-origin.stat().st_size
                    key=hashlib.sha256(packed).digest() if packed is not None else recordings._hash(origin,cancel)
                    dest=store/(key.hex()[:24]+"-"+origin.name[:130])
                    if len(origin.name)>130:
                        dest=dest.with_suffix(origin.suffix)
                    if dest.exists():
                        if dest.resolve().parent!=store or recordings._hash(dest,cancel)!=key:
                            dest=store/(uuid.uuid4().hex+"-"+origin.name)
                    if not dest.exists():
                        from io import BytesIO
                        with (BytesIO(packed) if packed is not None else origin.open("rb")) as src, dest.open("xb") as out:
                            staged.append(dest)
                            while chunk:=src.read(4194304):
                                recordings.cancelled(cancel)
                                out.write(chunk)
                                done+=len(chunk)
                                progress(done/max(1,size))
                            out.flush()
                            os.fsync(out.fileno())
                        if recordings._hash(dest,cancel)!=key:
                            raise OSError("素材复制不完整。")
                        register_copy(data,dest,key)
                    if str(dest) not in data["assets"]:
                        data["assets"].append(str(dest))
                    data.setdefault("sources",{})[self._identity(name)]=dest.name
                    selected.append(str(dest))
                move_assets(data,selected,folder)
                recordings.cancelled(cancel)
            return selected
        except BaseException:
            for file in staged:
                file.unlink(missing_ok=True)
            raise





class AssetCards(QStyledItemDelegate):
    def __init__(self,view):
        super().__init__(view)
        self.view=view

    def paint(self,p,option,index):
        p.save()
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            self.draw(p,option,index)
        finally:
            p.restore()

    def draw(self, p, option, index):
        from .sound_library import _asset
        from .title_library import transport_time

        view = self.view
        path = index.data(PATH)
        kind = index.data(CLASS)
        title = index.data(Qt.ItemDataRole.DisplayRole)
        dur = index.data(DURATION) or 0.
        missing = index.data(MISSING)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = path is not None and path == view.hover_path
        rect = QRectF(option.rect)
        stage = view.picture(rect)
        ratio = view.devicePixelRatioF()
        ease = view.states.lift(path)
        active = hovered and not missing
        if kind == "folder":
            self._folder(p, rect, title, index)
            return
        if kind == "import_recording":
            stage = stage.adjusted(0, 4, -1, 4)
            edge = QColor(ink.title)
            edge.setAlphaF(.13)
            pen = QPen(edge,1)
            pen.setDashPattern([4,3])
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(stage.adjusted(.5,.5,-.5,-.5),8,8)
            center = stage.center()
            glyph(p,"plus",QRectF(center.x()-10,center.y()-10,20,20),ink.mark)
            self._line(p,title,QRectF(stage.left(),stage.bottom()+4,stage.width(),16),12,ink.mark)
            return
        if view.grid:
            stage.translate(0, -1.5 * ease)
            card_shadow(p,stage,view.states.hover.value(path),ratio)
        elif selected or hovered:
            color=tone("selection" if selected else "title")
            if not selected:
                color.setAlphaF(.04)
            p.fillPath(continuous(QRectF(rect.x(),rect.y(),rect.width(),40),6),color)
        rounding = 9 if stage.width() >= 64 else 4
        outline=continuous(stage,rounding)
        p.fillPath(outline, tone("controlWell"))
        video = kind in ("recording","video")
        fraction = view.skim[1] if view.skim and view.skim[0] == path else None
        span = view.span(path)
        trim = view.edge if view.edge and view.edge[0] == path else None
        if trim and view._trim:
            span = view._trim
        if span and trim:
            fraction = span[0 if trim[3] == "left" else 1] / max(.001, dur)
        p.save()
        p.setClipPath(outline)
        if missing:
            p.save()
            p.setOpacity(.35)
            glyph(p,ICON.get(kind,"image"),QRectF(stage.center().x()-10,stage.center().y()-10,20,20),ink.mark)
            p.restore()
            if view.grid:
                if view.shared:
                    p.setPen(QColor(ink.body))
                    draw_line(p,stage,tr("文件缺失"),12,600,CENTER)
                else:
                    button=view.relink_box(rect).translated(0,-1.5*ease)
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(QColor(ink.focus))
                    p.drawRoundedRect(button,12,12)
                    p.setPen(QColor(ink.inverse))
                    draw_line(p,button,tr("重新关联"),12,600,CENTER)
        elif kind == "audio":
            self._wave(p, path, dur, stage, view, span)
        else:
            when = (.1 * dur if kind == "video" else 0.)
            if video and fraction is not None:
                when = dur * min(39, max(0, int(fraction * 40))) / 40
            if kind == "animation":
                img = view.motion_image(path)
            else:
                img = view.samples.get(path,when,320,200)
                if img is None and fraction is not None:
                    img = view.samples.get(path,0.,320,200)
            if img is not None:
                area = stage
                if kind == "animation" and not img.isNull():
                    scale = min(stage.width()/img.width(), stage.height()/img.height())
                    area = QRectF(0, 0, img.width()*scale, img.height()*scale)
                    area.moveCenter(stage.center())
                elif kind == "image" and ease > 0 and view.grid:
                    dx, dy = stage.width() * .0215 * ease, stage.height() * .0215 * ease
                    area = stage.adjusted(-dx, -dy, dx, dy)
                p.drawImage(area,img)
            else:
                glyph(p,ICON[kind],QRectF(stage.center().x()-10,stage.center().y()-10,20,20),ink.mark)
        if video and fraction is not None and not trim:
            x = stage.x() + clamp(fraction, 0., 1.) * stage.width()
            p.fillRect(QRectF(x-.75,stage.top()+5,1.5,max(1,stage.height()-10)),QColor("white"))
        if video and span and dur:
            a,b = span
            p.fillRect(QRectF(stage.x(),stage.y(),a/dur*stage.width(),stage.height()),QColor(0,0,0,107))
            p.fillRect(QRectF(stage.x()+b/dur*stage.width(),stage.y(),stage.width()*(1-b/dur),stage.height()),QColor(0,0,0,107))
        p.restore()
        if view.grid:
            trimming=video and not missing and (hovered or span is not None)
            marked=selected and not trimming
            edge=tone("action" if marked else "hairline")
            if marked and not view.hasFocus():
                edge=tone("title")
                edge.setAlphaF(.22)
            p.save()
            p.setClipPath(outline, Qt.ClipOperation.IntersectClip)
            p.setPen(QPen(edge,3. if marked else 1.3))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(outline)
            p.restore()
        if (video or kind == "audio") and dur > .05 and (span or hovered):
            self._range(p, stage, span, dur, ratio, video)
        if view.grid and video and dur > 0:
            selected_time = fraction * dur if trim and fraction is not None else (span[1] - span[0] if span else None)
            self._time(p, stage, dur, selected_time)
        if view.grid:
            name = QRectF(stage.x(), rect.top()+stage.height()+4, stage.width()-(28 if not missing else 0), 23)
        else:
            name = QRectF(stage.right()+8, stage.top(), max(1,rect.width()-66-(62 if active else 10)),16)
        self._line(p, title, name, 12 if view.grid else 13, ink.secondary if missing else
                   ink.title if hovered or not view.grid else ink.body)
        if missing and not view.grid and hovered and not view.shared:
            box=view.relink_box(rect)
            p.setPen(QColor(ink.title))
            draw_line(p,box,tr("重新关联"),12,600,CENTER)
        if not view.grid:
            label = tr("文件缺失" if missing else TYPES.get(kind,""))
            if not missing and video and dur:
                label += "  " + (transport_time(span[1]-span[0]) if span else short_time(dur))
            self._line(p, label, name.translated(0,16), 11, ink.secondary)
        if not missing and (view.grid or active):
            image = _asset("insert-hover" if view.grid else "insert-row",ratio)
            if not image.isNull():
                view.states.badge(p,view.plus(rect),image,path,"plus",accent=True,
                                  unlit=_asset("insert",ratio) if view.grid else None)
        if (active or path in view.favorites) and not missing:
            plate = min(21,13 + int(8*clamp((stage.width()-64)/82, 0, 1)))
            choice = "favorite-on" if path in view.favorites else "favorite"
            mark = _asset(choice + ("-" + str(plate) if view.grid else "-row"), ratio)
            if not mark.isNull():
                box=view.star(rect).translated(0, stage.y()-view.picture(rect).y())
                view.states.badge(p,box,mark,path,"favorite",accent=path in view.favorites)

    @staticmethod
    def _line(p, text, rect, size, color):
        p.setFont(font(size))
        p.setPen(QColor(color))
        crop = p.fontMetrics().elidedText(text,Qt.TextElideMode.ElideMiddle,max(1,int(rect.width())))
        p.drawText(rect,LEFT,crop)

    def _folder(self, p, rect, title, index):
        view = self.view
        key = index.data(FOLDER)
        body = view.folder_box(rect)
        active = clamp(view.states.drop.value(key),0.,1.)
        hot = clamp(view.states.folder.value(key),0.,1.)
        editing = view.editor and view.editor.property("key")==key
        color=tone("controlWell")
        if hot and not editing:
            color=between(color,QColor("#262626" if ink.dark else "#EAEAEB"),hot)
        shape=continuous(body,9)
        p.fillPath(shape,between(color,tone("selection"),active))
        if active:
            border=tone("action")
            border.setAlphaF(active)
            shape.addPath(continuous(body,9,3))
            p.fillPath(shape,border)
        side = 20 if editing else 21 if reduced() else 21 * (1+.12*active)
        glyph(p,"folder",QRectF(body.x()+20.5-side/2,body.y()+19-side/2,side,side),ink.action)
        if editing:
            return
        if key in view.generated_folders:
            p.setBrush(QColor(ink.raised))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(QRectF(body.left()+22,body.y()+7.5,10,10))
            glyph(p,"sparkle",QRectF(body.left()+22,body.y()+7.5,10,10),ink.action)
        count = str(len(view.folders.get(key, ())))
        digits = QFontMetrics(font(11)).horizontalAdvance(count)
        self._line(p,title,body.adjusted(39,0,-18-digits,0),12,ink.title)
        self._line(p,count,body.adjusted(body.width()-10-digits,0,-8,0),11,ink.secondary)

    @staticmethod
    def _wave(p, path, dur, stage, view, span):
        from .sound_library import peaks
        wave = view.samples.get(path,duration=dur) if dur else None
        if wave is None:
            glyph(p,"waveform",QRectF(stage.center().x()-9,stage.center().y()-9,18,18),ink.action)
            return
        gutter=6 if stage.width()<100 else 8
        width=max(1,stage.width()-2*gutter)
        values=peaks(wave,max(1,int(width/3)))
        step=width/max(1,len(values))
        a,b=span or (0.,dur)
        if span:
            p.fillRect(QRectF(stage.x()+gutter+a/dur*width,stage.top(),(b-a)/dur*width,stage.height()),
                       QColor(ink.accent))
        point=0.
        if view.listening==path:
            point=view.player.position()/1000.
        elif view.session and view.session.path==path:
            point=view.session.position
        for i,value in enumerate(values):
            x=stage.x()+gutter+(i+.5)*step
            h=max(1.,float(value)*(stage.height()-2*min(3,stage.height()*.1)))
            t=(i+.5)*dur/len(values)
            color=QColor(ink.mark if t<a or t>b else ink.secondary)
            color.setAlphaF(.35 if t<a or t>b else .7)
            if not view._trim and a<=t<point:
                color=QColor(ink.action)
            p.setPen(QPen(color,
                          min(2.5,step*.62), Qt.PenStyle.SolidLine,Qt.PenCapStyle.RoundCap))
            p.drawLine(QPointF(x,stage.center().y()-h*.5),QPointF(x,stage.center().y()+h*.5))

    @staticmethod
    def _range(p, stage, span, dur, ratio, video):
        from .sound_library import _asset
        a,b=span or (0.,dur)
        gutter=0 if video else (6 if stage.width()<100 else 8)
        width=max(1,stage.width()-2*gutter)
        left=stage.x()+gutter+width*a/dur
        right=stage.x()+gutter+width*b/dur
        h=round(clamp(stage.width()*.11,17.,26.))
        if span or video:
            p.setPen(QPen(QColor(ink.action),1.5))
            p.setBrush(Qt.BrushStyle.NoBrush)
            radius=(3 if span else (4 if stage.width()<64 else 9)) if video else min(4,(stage.height()-h)/2)
            outset=.5 if video else -.75
            p.drawRoundedRect(QRectF(left-outset,stage.y()-outset,right-left+2*outset,
                                     stage.height()+2*outset),radius,radius)
        for side, x in (("in", left - (7 if video else gutter)), ("out", right if video else right - 1)):
            if video:
                name = "video-"+side+"-"+("small" if stage.width()<100 else str(h))
                d = h+2
            else:
                name = side+"-"+str(h)
                d = h
            img = _asset(name,ratio)
            if not img.isNull():
                p.drawImage(QRectF(x,stage.center().y()-d/2,7 if video else gutter+1,d),img)

    @staticmethod
    def _time(p, stage, dur, selection):
        from .title_library import transport_time
        wide = stage.width()>=104
        if selection is None:
            text=short_time(dur)
        elif wide:
            text=transport_time(selection)
        elif selection<10:
            text=f"{selection:.2f} s"
        else:
            text=short_time(selection)
        scale=clamp((stage.width()-64)/82,0.,1.)
        inset=3+2*scale
        size=round(9+2*scale)
        height=size+5
        p.setFont(font(size,True))
        width=p.fontMetrics().horizontalAdvance(text)+2*inset
        available=stage.width()-(0 if wide else 24)-inset
        if width>available:
            p.setFont(font(max(7,size-1),True))
            width=min(available,p.fontMetrics().horizontalAdvance(text)+2*inset)
        badge=QRectF(stage.right()-width-inset if wide else stage.x()+inset,
                     stage.bottom()-height-inset if wide else stage.y()+inset,width,height)
        p.setBrush(QColor(0,0,0,153))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(badge,5,5)
        p.setPen(QColor("white"))
        p.drawText(badge,CENTER,text)


class MediaList(QListWidget):
    cardMetrics=Signal(int,float,float)
    insertRequested=Signal(object,str)
    playRequested=Signal()
    filesDropped=Signal(list)
    filesToFolder=Signal(list,str)
    moveRequested=Signal(list,str)
    removeRequested=Signal()
    previewRequested=Signal(object)
    favoriteRequested=Signal(str)
    backRequested=Signal()
    importRequested=Signal()
    nameCommitted=Signal(str,str)

    def __init__(self,samples,settings,spans):
        super().__init__()
        self.samples=samples
        self.settings=settings
        self.spans=spans
        self.skim=None
        self.edge=None
        self._trim=None
        self.trigger=None
        self.poster={}
        self.folders={}
        self.generated_folders=set()
        self.folder_width=0
        self.hover_folder = self.drop_folder = None
        self.motion_frames=None
        self.hover_path=None
        self.states=CardStates(self)
        self.pending_action=None
        self.listening=None
        self.session=None
        self.shared=False
        self.favorites={}
        self.editor=None
        self._empty=QLabel(self)
        self._empty.setAlignment(Qt.AlignmentFlag.AlignHCenter|Qt.AlignmentFlag.AlignTop)
        self._empty.setWordWrap(True)
        self._empty.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._empty.setStyleSheet(f"color:{ink.secondary};font-size:13px;")
        self._empty.hide()
        self._skip_preview=False
        self._tap_allowed=False
        self._last_tap=None
        self._drag_path=None
        self._anchor=None
        self._modifier_tap=None
        self.player=QMediaPlayer(self)
        self.output=QAudioOutput(self)
        self.player.setAudioOutput(self.output)
        self.player.positionChanged.connect(self._positioned)
        self.player.playbackStateChanged.connect(lambda *_:self.viewport().update())
        self.setItemDelegate(AssetCards(self))
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.setMouseTracking(True)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        self.setDefaultDropAction(Qt.DropAction.CopyAction)
        self.setMovement(QListView.Movement.Static)
        self.setUniformItemSizes(True)
        self.setSpacing(0)
        self.setResizeMode(QListView.ResizeMode.Adjust)
        self.itemClicked.connect(self._activate)
        self.zoom=settings.value("media/tile_width",-1.,type=float)
        if not math.isfinite(self.zoom):
            self.zoom=-1.
        if self.zoom<0 and settings.contains("media/zoom"):
            legacy=settings.value("media/zoom",35,type=int)
            if legacy!=35:
                self.zoom=round(68+legacy*.97)
        self.grid=settings.value("media/grid",True,type=bool)
        self.setFlow(QListView.Flow.LeftToRight)
        self.setWrapping(True)
        self.samples.ready.connect(self.viewport().update)
        self.resize_cards()

    def resize_cards(self):
        # MediaThumbnailGrid, EditorLibraryPanel.swift. The 14-point column
        # gap straddles adjacent tiles and the outer inset is also 14.
        # Qt wraps the first item to an empty second row when an icon grid
        # changes to exactly one full-width column. List rows never wrap.
        direction = QListView.Flow.LeftToRight if self.grid else QListView.Flow.TopToBottom
        if self.flow() != direction:
            self.setWrapping(self.grid)
            self.setFlow(direction)
        width=max(64,self.width()-2*self.frameWidth()-28)
        n=max(1,int((width+14)/116+.5))
        default=(width+14)/n-14
        card=min(width,max(64,default if self.zoom<0 else self.zoom))
        stride=card+14
        per_row=max(1,math.floor((width+14)/stride+1e-8))
        # Round successive edges rather than the width of every card. When
        # the next column would fit only after rounding, exclude that pixel
        # from Qt's wrapping area to match MediaThumbnailGrid.count.
        # QListView wraps a cell on an exact fit, so keep a one-pixel apron.
        right=6+max(0,width+15-round(per_row*stride)-round(stride))
        self.setViewportMargins(7 if self.grid else 14,4,right if self.grid else 14,0)
        regular=QSize(round(stride) if self.grid else width,round(card/1.6)+45 if self.grid else 54)
        # SwiftUI uses a separate 142pt adaptive grid before the thumbnails.
        # Lay both out in one scrolling view so renaming and dragging remain
        # anchored while the result list scrolls.
        folders = 0
        while folders < self.count() and self.item(folders).data(FOLDER):
            folders += 1
        variable=bool(folders or (self.grid and round(stride)*per_row!=round(stride*per_row)))
        self.setUniformItemSizes(not variable)
        self.setGridSize(QSize() if variable else regular)
        columns=max(1,(width+12)//154) if self.grid else 1
        self.folder_width=(width+12)/columns-12
        last=(folders-1)//columns
        self.cardMetrics.emit(width,default,card)
        for i in range(self.count()):
            hint=regular
            if i < folders:
                group,col=divmod(i,columns)
                space=self.folder_width+12
                start=round(col*space)
                right=width+12 if i==folders-1 else round((col+1)*space)
                hint=QSize(right-start if self.grid else width,56 if group==last else 50)
            elif self.grid and variable:
                col=(i-folders)%per_row
                hint=QSize(round((col+1)*stride)-round(col*stride),regular.height())
            self.item(i).setSizeHint(hint)
        self.viewport().update()
        self._empty.setGeometry(26,32,max(1,self.width()-52),max(1,self.height()-32))

    def message(self,text):
        self._empty.setText(text)
        self._empty.setVisible(bool(text))
        self._empty.raise_()

    def motion_image(self,path):
        if self.motion_frames is None:
            if not hasattr(self.window(), "resources") or not hasattr(self.window(), "cache_dir"):
                return None
            from .media_motion import MotionFrames
            self.motion_frames = MotionFrames(self)
            if self.hover_path == path:
                self.motion_frames.hover(path)
        return self.motion_frames.get(path)

    def _hover(self,path):
        if path==self.hover_path:
            return
        self.hover_path=path
        self.skim=None
        if self.motion_frames is not None:
            self.motion_frames.hover(path if path and media.kind(path) == "animation" else None)
        self.states.hover.select(path)
        self.states.accent.select(path)
        self.viewport().update()

    def rename(self,item,key):
        self.doItemsLayout()
        self.scrollToItem(item)
        box=self.visualItemRect(item)
        if item.data(FOLDER):
            box=self.folder_box(QRectF(box)).adjusted(38,7,-10,-7).toRect()
        elif self.grid:
            box=box.adjusted(7,box.height()-44,-7,-18)
        else:
            box=box.adjusted(43,4,-15,-18)
        field=QLineEdit(self.viewport())
        self.editor=field
        field.setProperty("key",key)
        field.setText(item.text())
        field.setAccessibleName(tr("文件夹名称" if item.data(FOLDER) else "重命名录制"))
        field.setGeometry(box)
        from .media_controls import inline_name_style
        field.setStyleSheet(inline_name_style())
        field.setFixedHeight(box.height())
        field.installEventFilter(self)
        def finish():
            if self.editor is not field:
                return
            self.editor=None
            value=field.text().strip()
            field.hide()
            field.deleteLater()
            if value:
                self.nameCommitted.emit(key,value)
        field.editingFinished.connect(finish)
        field.show()
        field.setFocus()
        field.selectAll()

    def eventFilter(self,obj,event):
        from PySide6.QtCore import QEvent
        if obj is getattr(self,"editor",None) and event.type() in (QEvent.Type.KeyPress,QEvent.Type.ShortcutOverride):
            if event.key()==Qt.Key.Key_Escape:
                event.accept()
                if event.type()==QEvent.Type.KeyPress:
                    self.editor=None
                    obj.hide()
                    obj.deleteLater()
                    self.setFocus()
                return True
        return super().eventFilter(obj,event)

    def resizeEvent(self,ev):
        super().resizeEvent(ev)
        self.resize_cards()

    def picture(self,rect):
        if self.grid:
            return rect.adjusted(7,0,-7,-45)
        return QRectF(rect.x()+6,rect.y()+4,52,32)

    def folder_box(self,rect):
        return QRectF(rect.x()+(7 if self.grid else 0),rect.y(),self.folder_width,38)

    def plus(self,rect):
        r=self.picture(rect)
        if self.grid:
            return QRectF(r.right()-23,r.bottom()+4,23,23)
        return QRectF(rect.right()-53,r.center().y()-11,22,22)

    def star(self,rect):
        r=self.picture(rect)
        if self.grid:
            return QRectF(r.right()-27,r.top(),27,27)
        return QRectF(rect.right()-28,r.center().y()-11,22,22)

    def relink_box(self,rect):
        stage=self.picture(rect)
        width=_run(tr("重新关联"),12,600)[-1]
        if self.grid:
            box=QRectF(0,0,min(width+20,stage.width()),24)
            box.moveCenter(stage.center())
            return box
        return QRectF(rect.right()-6-width,stage.center().y()-12,width,24)

    def _action_at(self,item,point):
        if not item or not (path:=item.data(PATH)):
            return None
        geometry=QRectF(self.visualItemRect(item))
        if item.data(MISSING):
            if not self.shared and self.relink_box(geometry).contains(point):
                return path,"relink"
            return None
        stage=self.picture(geometry)
        if self.grid:
            pad=math.floor(8*clamp((stage.width()-64)/82,0,1))/2
            star=QRectF(stage.right()-22-pad,stage.top()+pad,22,22)
        else:
            star=self.star(geometry)
        if star.contains(point):
            return path,"favorite"
        if self.plus(geometry).contains(point):
            return path,"plus"
        return None

    def span(self,path):
        return self.spans.get(path)

    def reset_tap(self):
        self._last_tap=None
        self._tap_allowed=False

    @property
    def preview_view(self):
        return self.session.preview_view if self.session is not None else None

    def _activate(self,item):
        if item.data(CLASS)=="import_recording":
            self.importRequested.emit()
            return
        if item.data(FOLDER):
            self.previewRequested.emit(item)
            return
        if self._modifier_tap:
            self._finish_multi_selection(item)
        elif item.isSelected():
            self._anchor=item.data(PATH)
        if not self._skip_preview and self.selectedItems() == [item]:
            # EditorMediaTapTracker counts two unmodified taps anywhere on
            # one tile, including when Windows doesn't send a double-click
            # because the pointer moved between those taps.
            path = item.data(PATH)
            now = monotonic()
            first, self._last_tap = self._last_tap, None
            track = self._tap_allowed and path and not item.data(MISSING)
            if (track and first and first[0] == path and
                    now - first[1] <= QApplication.doubleClickInterval() / 1000):
                self.insertRequested.emit(item,"")
                return
            self.previewRequested.emit(item)
            if track:
                self._last_tap = path, now
        elif self.preview_view is not None and self.selectedItems() != [item]:
            self.preview_view.dismiss()

    def stop(self):
        self.reset_tap()
        self.pending_action=None
        self.states.press.select(None)
        if self.preview_view is not None:
            self.preview_view.dismiss()
        self.player.stop()
        self.player.setSource(QUrl())
        self.listening=None
        self.edge=self.trigger=self._trim=None

    def _positioned(self,value):
        self.viewport().update()
        if self.listening in self.spans:
            a,b=self.spans[self.listening]
            if value/1000.>=b and self.player.isPlaying():
                self.player.pause()
                self.player.setPosition(round(a*1000))

    def audition(self,item,at=None):
        if not item or item.data(CLASS)!="audio" or item.data(MISSING):
            return
        path=item.data(PATH)
        if self.session is not None:
            if self.session.path == path:
                self.session.audition(point=at)
                return
            self.session.preview_view.dismiss()
        if self.listening==path and self.player.isPlaying() and at is None:
            self.player.pause()
            return
        self.playRequested.emit()
        a,b=self.spans.get(path,(0.,item.data(DURATION) or math.inf))
        if path!=self.listening:
            self.listening=path
            self.player.setSource(QUrl.fromLocalFile(path))
            at=a if at is None else at
        if at is not None or not a<=self.player.position()/1000<b:
            self.player.setPosition(round(1000*clamp(a if at is None else at,a,max(a,b-.02))))
        self.player.play()

    def viewportEvent(self,event):
        from PySide6.QtCore import QEvent
        if event.type()==QEvent.Type.ToolTip:
            from PySide6.QtWidgets import QToolTip
            point=event.pos()
            item=self.itemAt(point)
            handle=self._handle(item,point)
            if handle and not self._action_at(item,point):
                title=tr("入点" if handle[3]=="left" else "出点")
                detail=tr("按住 Alt 拖动微调，双击恢复整段")
                QToolTip.showText(event.globalPos(),title+" · "+detail,self.viewport())
                return True
        return super().viewportEvent(event)

    def _handle(self,item,pt):
        if item is None or item.data(MISSING) or item.data(CLASS) not in ("recording","video","audio"):
            return None
        r=self.picture(QRectF(self.visualItemRect(item)))
        duration=item.data(DURATION)
        if not duration or duration<=.05:
            return None
        path=item.data(PATH)
        a,b=self.spans.get(path,(0.,duration))
        x=pt.x()-r.x()
        video=item.data(CLASS)!="audio"
        gutter=0 if video else (6 if r.width()<100 else 8)
        width=max(1.,r.width()-2*gutter)
        left,right=gutter+a*width/duration,gutter+b*width/duration
        inset=min(5.,max(0.,(right-left-10)/2))
        clearance=max(0.,57-r.height()) if video and r.width()>=64 else 0.
        height=max(1.,min(42.,r.height()-clearance))
        if abs(pt.y()-r.center().y())>height/2:
            return None
        extent=clamp(r.width()*.12,11.,16.)
        outside=7 if video else 0
        if left-min(left+outside,extent)<=x<=left+inset:
            return path,duration,r,"left",width
        if right-inset<=x<=right+min(r.width()-right+outside,extent):
            return path,duration,r,"right",width
        return None

    def _trim_to(self,event):
        """EditorMediaRangeHandles applies only the newest movement, even on release."""
        from .sound_library import adjusted
        path,duration,_,side,width=self.edge
        x=event.globalPosition().x()
        delta=x-self._drag_x
        if self._trim is None:
            if abs(delta)<1:
                return
            if self.listening==path:
                self.player.pause()
            if self.session and self.session.path==path:
                self.session.pause()
        initial=self._trim or self.span(path) or (0.,duration)
        self._trim=adjusted(initial,side=="left",delta,width,duration,
                            bool(event.modifiers()&Qt.KeyboardModifier.AltModifier))
        self._drag_x=x

    def mouseDoubleClickEvent(self,ev):
        if ev.button()==Qt.MouseButton.LeftButton:
            self._last_tap=None
            item=self.itemAt(ev.position().toPoint())
            if (self._action_at(item,ev.position()) or self._selection_modifiers(ev)
                    or item and item.data(MISSING)):
                self.mousePressEvent(ev)
                return
            handle=self._handle(item,ev.position())
            if handle:
                self.edge=self._trim=None
                self.spans.pop(handle[0],None)
                if self.session and self.session.path==handle[0]:
                    self.session.select(None)
                self.viewport().update()
                return
        super().mouseDoubleClickEvent(ev)

    @staticmethod
    def _selection_modifiers(event):
        flags=Qt.KeyboardModifier
        return bool(event.modifiers() & (flags.ControlModifier | flags.ShiftModifier))

    def _finish_multi_selection(self,item):
        """EditorMediaSelection uses the last added card as a persistent range anchor."""
        path=item.data(PATH)
        if not path:
            return
        flags=Qt.KeyboardModifier
        anchor,selected,mods=self._modifier_tap
        union=mods & flags.ControlModifier
        if mods & flags.ShiftModifier and selected:
            order=[p for row in range(self.count()) if (p:=self.item(row).data(PATH))]
            start=anchor if anchor in selected else next((p for p in order if p in selected),None)
            if start in order:
                a,b=sorted([order.index(start),order.index(path)])
                span=set(order[a:b+1])
                selected=selected|span if union else span
                anchor=start
        elif union:
            selected.symmetric_difference_update([path])
            if path in selected:
                anchor=path
        else:
            selected={path}
        if len(selected)<=1:
            anchor=next(iter(selected),None)
        self._anchor=anchor if anchor in selected else None
        self.setCurrentItem(item,QItemSelectionModel.SelectionFlag.NoUpdate)
        for row in range(self.count()):
            card=self.item(row)
            active=card.data(PATH) in selected
            if card.isSelected()!=active:
                card.setSelected(active)

    def mousePressEvent(self,ev):
        self.trigger=self.edge=self._trim=None
        self.pending_action=None
        pt=ev.position()
        item=self.itemAt(pt.toPoint())
        self._drag_path=None
        self._modifier_tap=None
        self._tap_allowed=ev.button()==Qt.MouseButton.LeftButton and not self._selection_modifiers(ev)
        if not self._tap_allowed or not item or not item.isSelected():
            self._last_tap=None
        if ev.button()==Qt.MouseButton.RightButton:
            # A folder menu acts on the current media selection. A secondary
            # click on a selected card must not reduce it to a single item.
            if item and item.data(PATH) and not item.isSelected():
                self.setCurrentItem(item)
            return
        if not item and ev.button()==Qt.MouseButton.LeftButton:
            self.stop()
        if item and ev.button()==Qt.MouseButton.LeftButton:
            if item.data(CLASS) in ("folder","import_recording"):
                return super().mousePressEvent(ev)
            geometry=QRectF(self.visualItemRect(item))
            r=self.picture(geometry)
            path=item.data(PATH)
            self._drag_path=path
            if action:=self._action_at(item,pt):
                self._last_tap=None
                self.pending_action=action
                self._hover(path)
                self.states.hot.select(action)
                self.states.press.select(action)
                return
            if self._selection_modifiers(ev):
                selected={i.data(PATH) for i in self.selectedItems() if i.data(PATH)}
                self._modifier_tap=(self._anchor,selected,ev.modifiers())
                return super().mousePressEvent(ev)
            handle=self._handle(item,pt)
            if handle:
                self._last_tap=None
                self.setCurrentItem(item)
                self.edge=handle
                self._drag_x=ev.globalPosition().x()
                return
            d=item.data(DURATION)
            if self._tap_allowed and d and r.contains(pt) and item.data(CLASS) in ("audio","recording","video"):
                if item.data(CLASS)=="audio":
                    gutter=6 if r.width()<100 else 8
                    t=clamp((pt.x()-r.left()-gutter)/max(1,r.width()-2*gutter),0,1)*d
                    self.trigger=(item,t,pt)
        super().mousePressEvent(ev)

    def mouseMoveEvent(self,ev):
        pt=ev.position()
        item=self.itemAt(pt.toPoint())
        self._hover(item.data(PATH) if item else None)
        folder=item.data(FOLDER) if item else None
        if folder != self.hover_folder:
            self.hover_folder=folder
            self.states.folder.select(folder)
            self.viewport().update()
        action=self._action_at(item,pt)
        self.states.hot.select(action)
        if self.pending_action:
            self.states.press.select(action if self.pending_action==action else None)
            return
        cursor=Qt.CursorShape.ArrowCursor
        if self.edge:
            self._trim_to(ev)
            self.viewport().update()
            return
        if self.trigger and (pt-self.trigger[2]).manhattanLength()>4:
            self.trigger=None
        if item:
            path=item.data(PATH)
            kind=item.data(CLASS)
            r=self.picture(QRectF(self.visualItemRect(item)))
            if r.contains(pt) and item.data(DURATION) and kind in ("audio","video","recording"):
                d=item.data(DURATION)
                fract=clamp((pt.x()-r.left())/r.width(),0.,.999)
                self.skim=(path,fract)
                a,b=self.spans.get(path,(0.,d))
                if min(abs(fract*d-a),abs(fract*d-b))*r.width()/d<5:
                    cursor=Qt.CursorShape.SizeHorCursor
                elif kind=="audio":
                    cursor=Qt.CursorShape.PointingHandCursor
        if action:
            cursor=Qt.CursorShape.PointingHandCursor
        elif self._handle(item,pt):
            cursor=Qt.CursorShape.SizeHorCursor
        self.viewport().setCursor(cursor)
        self.viewport().update()
        super().mouseMoveEvent(ev)

    def mouseReleaseEvent(self,ev):
        self._drag_path=None
        if self.pending_action and ev.button()==Qt.MouseButton.LeftButton:
            pending,self.pending_action=self.pending_action,None
            item=self.itemAt(ev.position().toPoint())
            self.states.press.select(None)
            if self._action_at(item,ev.position())==pending:
                if pending[1]=="favorite":
                    self.favoriteRequested.emit(pending[0])
                else:
                    self.insertRequested.emit(item,"")
            return
        if self.edge:
            path,d=self.edge[:2]
            self._trim_to(ev)
            trim,self.edge,self._trim=self._trim,None,None
            if trim:
                if self.session is not None and self.session.path==path:
                    self.session.select(trim)
                elif trim==(0.,d):
                    self.spans.pop(path,None)
                else:
                    self.spans[path]=trim
            self.viewport().update()
            return
        self._skip_preview = self.trigger is not None
        if self.trigger:
            item,t,pt=self.trigger
            self.trigger=None
            self.audition(item,t)
        try:
            super().mouseReleaseEvent(ev)
        finally:
            self._skip_preview=False
            self._modifier_tap=None

    def leaveEvent(self,ev):
        self._hover(None)
        self.hover_folder=None
        self.states.folder.select(None)
        self.states.press.select(None)
        self.states.hot.select(None)
        self.skim=None
        self.viewport().update()
        super().leaveEvent(ev)

    def hideEvent(self,ev):
        self._hover(None)
        self.pending_action=self.hover_folder=self.drop_folder=None
        self.states.clear()
        super().hideEvent(ev)

    def keyPressEvent(self,ev):
        selected=self.selectedItems()
        item=selected[0] if len(selected)==1 and selected[0].data(PATH) else None
        if ev.key()==Qt.Key.Key_Space and item and item.data(CLASS)=="audio":
            self.audition(item)
        elif ev.key() in (Qt.Key.Key_Escape,Qt.Key.Key_Back):
            if selected:
                self.stop()
                self.clearSelection()
            else:
                self.backRequested.emit()
        elif ev.key() in (Qt.Key.Key_Return,Qt.Key.Key_Enter) and item:
            self.insertRequested.emit(item,"")
        elif ev.key() in (Qt.Key.Key_Delete,Qt.Key.Key_Backspace):
            self.removeRequested.emit()
        elif ev.key() in (Qt.Key.Key_Left,Qt.Key.Key_Right,Qt.Key.Key_Up,Qt.Key.Key_Down):
            super().keyPressEvent(ev)
        else:
            ev.ignore()

    def startDrag(self,actions):
        self._last_tap=None
        item=self.currentItem()
        if self._drag_path:
            item=next((i for i in self.selectedItems() if i.data(PATH)==self._drag_path),None)
        if not item or not item.isSelected() or not item.data(PATH) or item.data(MISSING):
            return
        self.trigger=None
        mime=QMimeData()
        mime.setUrls([QUrl.fromLocalFile(item.data(PATH))])
        drag=QDrag(self)
        drag.setMimeData(mime)
        drag.setPixmap(self.viewport().grab(self.visualItemRect(item)))
        drag.exec(Qt.DropAction.CopyAction)

    def folder_targets(self,path):
        # Only folder drops expand one dragged card to its live selection.
        # QUrl can normalize Windows directory separators.
        selected=[i.data(PATH) for i in self.selectedItems() if i.data(PATH)]
        return selected if any(Path(p)==Path(path) for p in selected) else [path]

    def dragEnterEvent(self,ev):
        if ev.mimeData().hasUrls():
            ev.acceptProposedAction()

    def dragMoveEvent(self,ev):
        if ev.mimeData().hasUrls():
            item=self.itemAt(ev.position().toPoint())
            folder=item.data(FOLDER) if item else None
            if folder and self.shared and ev.source() is not self:
                self.drop_folder=None
                self.states.drop.select(None)
                self.viewport().update()
                ev.ignore()
                return
            if self.drop_folder != folder:
                self.drop_folder=folder
                self.states.drop.select(folder)
                self.viewport().update()
            ev.acceptProposedAction()

    def dragLeaveEvent(self,ev):
        self.drop_folder=None
        self.states.drop.select(None)
        self.viewport().update()
        super().dragLeaveEvent(ev)

    def dropEvent(self,ev):
        self.drop_folder=None
        self.states.drop.select(None)
        self.viewport().update()
        paths=[u.toLocalFile() for u in ev.mimeData().urls() if u.isLocalFile()]
        item=self.itemAt(ev.position().toPoint())
        if paths and ev.source() is self:
            if item and item.data(FOLDER):
                self.moveRequested.emit(self.folder_targets(paths[0]),item.data(FOLDER))
        elif paths and item and item.data(FOLDER):
            if self.shared:
                ev.ignore()
                return
            self.filesToFolder.emit(paths,item.data(FOLDER))
        elif paths:
            self.filesDropped.emit(paths)
        ev.acceptProposedAction()
