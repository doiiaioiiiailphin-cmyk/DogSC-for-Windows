"""EditorTitleSceneShelf and TitleTemplateShelf. Previews use the original silent movies."""
from __future__ import annotations

from functools import lru_cache
from collections import deque
from math import nextafter
from pathlib import Path
import re
import time

import av
from PySide6.QtCore import QEvent, QEasingCurve, QPoint, QPointF, QRectF, QSize, Qt, QTimer, QVariantAnimation
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QAbstractButton, QFileDialog, QGridLayout, QLayout, QSizePolicy, QWidget,
)
from shiboken6 import isValid

from ui_motion import continuous, reduced
from . import title_design as art, title_templates as tmpl
from .app_dialog import Action, AppDialog, decision
from .button_surfaces import install
from .jobs import Job, image_bgr, thumb_pool
from .library_notice import recycle_label
from .measured_text import draw_line
from .theme import button, col, glyph, icon, ink, label, line, menu, panel, row, scroll, tool, tr
from .title_library import TitleTile, tool_row, FACES
from .title_scenes import drop_title

ALIGN=Qt.AlignmentFlag
MINE="我的模板"


def _movie(resources,key):
    return art.scene_root(resources)/"Previews"/(key+".mp4")


def _play_scene(resources,key,frames,cancel):
    """One cached decoder, one pending frame. Never block a shelf paint on I/O."""
    with av.open(str(_movie(resources,key))) as movie:
        stream=movie.streams.video[0]
        stream.codec_context.thread_count=1
        fps=float(stream.average_rate or 24)
        while not cancel():
            began=time.monotonic()
            count=0
            for frame in movie.decode(stream):
                if cancel():
                    return
                count+=1
                remaining=began+count/fps-time.monotonic()
                if remaining>0:
                    frames.append(image_bgr(frame.to_ndarray(format="bgr24")))
                    time.sleep(min(remaining,1/fps))
            if not count:
                return
            movie.seek(0,stream=stream)


@lru_cache(maxsize=40)
def _poster(resources,key):
    from .media import thumbnail
    return image_bgr(thumbnail(_movie(resources,key),art.SCENES[key]["poster"],384,216))


@lru_cache(maxsize=32)
def _bundled(key):
    return QImage(str(Path(__file__).with_name("title_assets")/f"scene-{key}.jpg"))


def _rounded(p,rect,image,radius,personal=False):
    p.save()
    if radius:
        p.setClipPath(continuous(rect,radius),Qt.ClipOperation.IntersectClip)
    else:
        p.setClipRect(rect,Qt.ClipOperation.IntersectClip)
    if personal:
        from .title_stage import backdrop
        backdrop(p,rect)
    if image and not image.isNull():
        p.drawImage(rect,image)
    elif personal:
        glyph(p,"text",QRectF(rect.center().x()-8,rect.center().y()-8,16,16),QColor(255,255,255,166))
    p.restore()


def _curve():
    curve=QEasingCurve(QEasingCurve.Type.BezierSpline)
    curve.addCubicBezierSegment(QPointF(.22,.8),QPointF(.22,1.),QPointF(1.,1.))
    return curve


def _button(w,ident,text):
    w.setProperty("accessibilityIdentifier","editor.titles."+ident)
    w.setAccessibleName(text)
    w.setCursor(Qt.CursorShape.PointingHandCursor)
    w.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    w.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed)


class Folder(QAbstractButton):
    def __init__(self,shelf,name):
        super().__init__()
        self.shelf,self.name=shelf,name
        self.progress=0.
        self.setFixedHeight(48)
        _button(self,"mine" if name==MINE else "folder."+name,tr(name))
        self.setText(tr(name))
        self.setAccessibleDescription(tr("已收起"))
        self.clicked.connect(lambda:shelf.toggle(name))
        install(self,"toolbarWide")

    def contextMenuEvent(self,event):
        if self.name==MINE:
            menu(self,[("新建模板…",self.shelf.new),("导入模板…",self.shelf.pick)],event.globalPos())

    def paintEvent(self,event):
        opened=self.name==self.shelf.active
        targeted=self.name==MINE and self.shelf.targeted
        with QPainter(self) as p:
            p.setRenderHints(QPainter.RenderHint.Antialiasing|QPainter.RenderHint.SmoothPixmapTransform)
            box=QRectF(self.rect())
            path=continuous(box,9)
            p.fillPath(path,QColor(ink.selection if opened else ink.divider if self.underMouse() else ink.control))
            w,h=box.width(),box.height()
            glyph(p,"folder",QRectF(12,h/2-8.5,17,17),ink.focus if opened else ink.body)
            p.setPen(QColor(ink.focus if opened else ink.title))
            draw_line(p,QRectF(38,0,max(0,w-178),h),self.text(),12.5,600,minimum_scale=.88)
            p.setPen(QColor(ink.secondary))
            values=art.FOLDERS.get(self.name,self.shelf.catalog.entries)
            if targeted:
                p.setPen(QPen(QColor(ink.action),1.5,Qt.PenStyle.DashLine))
                p.drawPath(continuous(box.adjusted(.75,.75,-.75,-.75),9))
                glyph(p,"download",QRectF(w-139,h/2-7,14,14),ink.focus)
                draw_line(p,QRectF(w-119,0,84,h),".dogsctitle",12,600,ALIGN.AlignRight)
            elif values:
                shown=values[:2]
                for i,value in enumerate(shown):
                    image=self.shelf.posters.get(value if isinstance(value,str) else value["digest"])
                    _rounded(p,QRectF(w-47-(len(shown)-i)*44,(h-23)/2,40,23),image,4,self.name==MINE)
                draw_line(p,QRectF(w-47,0,12,h),str(len(values)),11,500,ALIGN.AlignHCenter,mono=True)
            else:
                draw_line(p,QRectF(w-140,0,105,h),tr("新建或导入"),11.5,400,ALIGN.AlignRight)
            p.translate(w-19,h/2)
            p.rotate(self.progress*90)
            glyph(p,"chevron",QRectF(-7,-7,14,14),ink.focus if opened else ink.secondary)


class SceneTile(TitleTile):
    def __init__(self,shelf,scene=None,entry=None):
        QAbstractButton.__init__(self)
        self.shelf,self.ui=shelf,shelf.ui
        self.scene,self.entry=scene,entry
        self.face=scene or entry["id"]
        self.down_point=None
        info=art.SCENES[scene] if scene else entry
        self.main=not info["overlay"] if scene else info["primary"]
        self.title_duration=info["duration"]
        name=tr(info["name"]) if scene else info["name"]
        self.setText(name)
        self.action_title="插入到主轨" if self.main else "叠加到画面"
        description=name+" · "+tr(self.action_title)
        _button(self,"scene."+scene if scene else "template."+entry["id"],description)
        self.setToolTip(description+"\n"+tr("点按添加，或拖到画布、时间线") if scene else description)
        self.setMinimumHeight(72)
        self.setFixedHeight(90)
        self.clicked.connect(lambda:self.place())
        if scene:
            self.option=tool("pencil","自定义为新模板…",lambda:shelf.new(scene),24,13,ink.title)
            self.option.setStyleSheet("QToolButton{background:"+ink.sheet+";border:0;border-radius:12px;}")
            self.option.hide()
        else:
            self.option=tool("ellipsis","模板选项",lambda:self.actions(),26,15)
        self.option.setParent(self)
        self.option.setVisible(not scene)
        self.delay=QTimer(self,interval=125,singleShot=True)
        self.delay.timeout.connect(self.play)
        self.tick=QTimer(self,interval=16)
        self.tick.timeout.connect(self.next_frame)
        self.hover_job=None
        self.frame=None
        self.playing=None

    def resizeEvent(self,event):
        h=round(self.width()*9/16)+28
        if h!=self.height():
            self.setFixedHeight(h)
        self.option.move(self.width()-(30 if self.scene else 28),6 if self.scene else h-27)

    def drag_preview(self,pos):
        self.stop()
        dpr=self.devicePixelRatioF()
        thumb=QPixmap(round(144*dpr),round(81*dpr))
        thumb.setDevicePixelRatio(dpr)
        thumb.fill(Qt.GlobalColor.transparent)
        with QPainter(thumb) as p:
            p.setRenderHints(QPainter.RenderHint.Antialiasing|QPainter.RenderHint.SmoothPixmapTransform)
            image=self.shelf.posters.get(self.scene or self.entry["digest"])
            _rounded(p,QRectF(0,0,144,81),image,7,bool(self.entry))
        return thumb,QPoint(round(pos.x()*144/self.width()),round(pos.y()*81/self.height()))

    def spec(self):
        if self.scene:
            return dict(title_scene_id=self.scene)
        return dict(title_template=self.entry["id"],digest=self.entry["digest"])

    def place(self,main=None):
        editor=self.ui.window()
        drop_title(editor,dict(self.spec(),on_main=main),self.ui.doc.position)
        editor.inspector.prepare_title_sections()

    def actions(self,point=None):
        actions=[]
        if self.scene:
            if self.main:
                actions.append(("插入到主轨",lambda:self.place(True)))
            actions.extend([("叠加到画面",lambda:self.place(False)),None,("自定义为新模板…",lambda:self.shelf.new(self.scene))])
        else:
            entry=self.entry
            one=entry["singleDesign"]
            actions.append((self.action_title,self.place))
            if one:
                actions.append(("叠加到画面" if self.main else "插入到主轨",lambda:self.place(not self.main)))
            actions.extend([None,("编辑模板…" if one else "查看组合与改名…",lambda:self.shelf.open(entry)),
                           ("另存为新模板…",lambda:self.shelf.open(entry,True))])
            if one:
                actions.append(("让 AI 改编…",lambda:self.shelf.ai(entry)))
            actions.extend([("导出模板…",lambda:self.shelf.export(entry)),None,
                           (recycle_label("移到废纸篓"),lambda:self.shelf.remove(entry))])
        menu(self.option if point is None else self,actions,point)

    def contextMenuEvent(self,event):
        self.actions(event.globalPos())

    def enterEvent(self,event):
        if self.scene:
            self.option.show()
        if not reduced():
            self.delay.start()
        self.update()
        super().enterEvent(event)

    def stop(self):
        self.tick.stop()
        self.delay.stop()
        if self.hover_job is not None:
            self.hover_job.cancel()
            self.hover_job=None
        self.frame=self.playing=None
        self.update()

    def hideEvent(self,event):
        self.stop()
        super().hideEvent(event)

    def leaveEvent(self,event):
        self.stop()
        if self.scene:
            self.option.hide()
        super().leaveEvent(event)

    def play(self):
        if not self.isVisible() or not self.underMouse() or self.hover_job is not None:
            return
        # Hovering another tile cancels all decode work on the previous one.
        # Do not queue old frames while the editor is laying out new controls.
        frames=self.playing=deque(maxlen=1)
        shelf,entry,key=self.shelf,self.entry,self.scene
        def render(_,cancel):
            if key:
                _play_scene(shelf.resources,key,frames,cancel)
            else:
                shelf.play_template(entry,frames,cancel)
        def ended(_):
            if isValid(self) and self.playing is frames:
                self.stop()
        self.hover_job=Job(render,ended,ended,executor=thumb_pool)
        self.destroyed.connect(self.hover_job.cancel)
        self.tick.start()

    def next_frame(self):
        if not self.isVisible() or not self.underMouse() or not self.window().isActiveWindow() or reduced():
            self.stop()
        elif self.playing:
            self.frame=self.playing.pop()
            self.update()

    def paintEvent(self,event):
        w,h=self.width(),self.height()
        active=self.underMouse()
        with QPainter(self) as p:
            p.setRenderHints(QPainter.RenderHint.Antialiasing|QPainter.RenderHint.SmoothPixmapTransform)
            shape=continuous(QRectF(self.rect()),9)
            p.setClipPath(shape)
            p.fillPath(shape,QColor(ink.selection if active else ink.control))
            image=self.frame or self.shelf.posters.get(self.scene or self.entry["digest"])
            _rounded(p,QRectF(0,0,w,h-28),image,0,bool(self.entry))
            if self.entry:
                text=f"{self.title_duration:.2f}".rstrip("0").rstrip(".")+"s"
                width=8+len(text)*7
                badge=QRectF(w-width-5,h-49,width,16)
                p.fillPath(continuous(badge,4),QColor(0,0,0,148))
                p.setPen(QColor("#ffffff"))
                draw_line(p,badge,text,11,500,ALIGN.AlignHCenter,mono=True)
            icon="layers" if self.entry and self.entry["count"]>1 else "film" if self.main else "text"
            glyph(p,icon,QRectF(7,h-20.5,13,13),ink.focus if active else ink.secondary)
            p.setPen(QColor(ink.focus if active else ink.title))
            draw_line(p,QRectF(24,h-28,w-57,28),self.text(),11.5,400,minimum_scale=.84)
            if self.scene:
                p.setPen(QColor(ink.secondary))
                draw_line(p,QRectF(w-37,h-28,30,28),f"{self.title_duration:g}s",10.5,500,ALIGN.AlignRight,mono=True)
            if active:
                p.setPen(QPen(QColor(ink.action),1.25))
                p.drawPath(continuous(QRectF(self.rect()).adjusted(.625,.625,-.625,-.625),9))


class TitleShelf(QWidget):
    def __init__(self,ui):
        super().__init__()
        self.ui=ui
        self.catalog=tmpl.Library(ui.host.data)
        self.active=None
        self.targeted=False
        self.setAcceptDrops(True)
        self.resources=ui.window().resources
        self.cache=ui.window().cache_dir
        self.posters={}
        self.pending=set()
        self.sections={}
        self.body=col(self,(12,14,12,14),6)
        self.body.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        self.body.addWidget(tool_row("添加标题","text",lambda:ui.createTitle.emit(dict(text=tr("输入标题"),face="bold"))))
        grid=QGridLayout()
        grid.setSpacing(7)
        grid.setContentsMargins(0,0,0,0)
        for i,face in enumerate(FACES):
            grid.addWidget(TitleTile(ui,face),i//2,i%2)
        self.body.addLayout(grid)
        border=col(margin=(0,7,0,7))
        border.addWidget(line())
        self.body.addLayout(border)
        for name in (MINE,*art.FOLDERS):
            group=col()
            header=Folder(self,name)
            group.addWidget(header)
            wrapper=QWidget()
            wrapper.setFixedHeight(0)
            slot=col(wrapper)
            group.addWidget(wrapper)
            self.body.addLayout(group)
            self.sections[name]=(header,wrapper,slot)
        self.body.addStretch()
        self.view=scroll(self)
        self.setAutoFillBackground(False)
        self.view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.view.viewport().installEventFilter(self)
        self.anim=QVariantAnimation(self)
        self.anim.setEasingCurve(_curve())
        self.anim.valueChanged.connect(self.progress)
        self.anim.finished.connect(self.finish)
        self.changes={}
        self.request_posters()

    def eventFilter(self,obj,event):
        if event.type()==QEvent.Type.Resize and obj is self.view.viewport():
            height=max(44,min(55,(obj.height()-225)//9))
            for h,wrapper,slot in self.sections.values():
                h.setFixedHeight(height)
            if self.active and not self.changes:
                QTimer.singleShot(0,self,self.adjust)
        return super().eventFilter(obj,event)

    def adjust(self):
        if self.active and not self.changes:
            _,wrap,slot=self.sections[self.active]
            if slot.count():
                wrap.setFixedHeight(slot.itemAt(0).widget().sizeHint().height())

    def showEvent(self,event):
        self.reload()
        inspector = getattr(self.ui.window(), "inspector", None)
        if inspector is not None:
            inspector.prepare_title_sections()
        super().showEvent(event)

    def request_posters(self):
        for key in (k for v in art.FOLDERS.values() for k in v[:2]):
            self._request(key)
        for entry in self.catalog.entries[:2]:
            self._request(entry)

    def _request(self,source):
        key=source if isinstance(source,str) else source["digest"]
        if key in self.posters or key in self.pending:
            return
        if isinstance(source,str):
            poster=_bundled(key)
            if not poster.isNull():
                self.posters[key]=poster
                return
        self.pending.add(key)
        def load(progress,cancel):
            if isinstance(source,str):
                return _poster(self.resources,source)
            return self.personal_poster(source,cancel)
        def show(image):
            if isValid(self):
                self.pending.discard(key)
                self.posters[key]=image
                for header,_,_ in self.sections.values():
                    header.update()
                for tile in self.findChildren(SceneTile):
                    tile.update()
        Job(load,show,lambda e:self.pending.discard(key),executor=thumb_pool)

    def personal_poster(self,entry,cancel):
        from .title_stage import preview
        draft=self.catalog.load(entry)
        return preview(draft,self.resources,self.cache,[tmpl.poster(draft)],448,252,cancel)[0]

    def play_template(self,entry,frames,cancel):
        from motion.render import PreviewPages
        from .title_stage import preview
        draft=self.catalog.load(entry)
        duration=tmpl.duration(draft)
        pages=PreviewPages()
        began=time.monotonic()
        try:
            while not cancel():
                now=time.monotonic()
                t=min((now-began) % (duration+.34),nextafter(duration,0.))
                frame=preview(draft,self.resources,self.cache,[t],320,180,cancel,pages)[0]
                if cancel():
                    return
                frames.append(frame)
                time.sleep(max(.001,1/24-(time.monotonic()-now)))
        finally:
            pages.close()

    def _content(self,name):
        container=QWidget()
        box=col(container,(0,8,0,6),8)
        if name==MINE:
            strip=row(gap=8)
            for text,symbol,fn in (("新建模板","plus",self.new),("AI 制作","sparkle",self.ai),("导入","download",self.pick)):
                btn=button(text,fn,symbol,size=15)
                btn.setFixedHeight(32)
                btn.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed)
                btn.setStyleSheet("QPushButton{background:"+ink.control+";border-radius:9px;padding:0;font-size:12px;}")
                if symbol=="download":
                    self.import_button=btn
                strip.addWidget(install(btn,"toolbarWide"),1)
            self.highlight_drop(self.targeted)
            box.addLayout(strip)
            from .title_workshop import capture_title
            self.save_selection=button("将时间线选区存为模板",lambda:capture_title(self.ui.window()),"layers")
            self.save_selection.setFixedHeight(30)
            self.save_selection.setStyleSheet("text-align:left;padding:0 8px;color:"+ink.focus+";")
            arrow=label("")
            arrow.setPixmap(icon("chevron",13,ink.focus).pixmap(13,13))
            arrow.setStyleSheet("padding:0")
            arrow.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            row(self.save_selection,(0,0,8,0)).addWidget(arrow,0,ALIGN.AlignRight)
            box.addWidget(install(self.save_selection,"toolbarWide"))
            self.sync()
            for condition,text in ((self.catalog.unreadable,"部分模板无法读取，已保留原文件。"),
                (not self.catalog.entries,"将鼠标移到下方的动态标题，点铅笔就能从已有样式开始。")):
                if condition:
                    hint=label(text,"small")
                    hint.setWordWrap(True)
                    hint.setContentsMargins(4,3,4,3)
                    box.addWidget(hint)
        entries=art.FOLDERS[name] if name!=MINE else self.catalog.entries
        if entries:
            columns=3 if self.view.viewport().width()>=515 else 2
            grid=QGridLayout()
            grid.setContentsMargins(0,0,0,0)
            grid.setSpacing(8)
            for i,source in enumerate(entries):
                self._request(source)
                tile=SceneTile(self,source) if name!=MINE else SceneTile(self,entry=source)
                grid.addWidget(tile,i//columns,i%columns)
            for n in range(columns):
                grid.setColumnStretch(n,1)
            box.addLayout(grid)
        return container

    def sync(self):
        btn=getattr(self,"save_selection",None)
        if btn and isValid(btn):
            from .title_workshop import can_capture
            btn.setVisible(can_capture(self.ui.doc.selected()))
            QTimer.singleShot(0,self,self.adjust)

    def reload(self,reveal=False):
        old=self.catalog.entries
        self.catalog.refresh()
        if old!=self.catalog.entries or reveal:
            self.request_posters()
            self.sections[MINE][0].update()
            if self.active==MINE or reveal:
                self.toggle(MINE,force=True)

    def toggle(self,name,force=False):
        self.anim.stop()
        self.active=name if self.active!=name or force else None
        self.changes={}
        for key,(header,wrap,slot) in self.sections.items():
            opened=key==self.active
            if opened and (force or not slot.count()):
                if slot.count():
                    old=slot.takeAt(0).widget()
                    old.hide()
                    old.deleteLater()
                content=self._content(key)
                slot.addWidget(content)
                content.resize(max(1,self.view.viewport().width()-24),content.sizeHint().height())
                content.layout().activate()
                content.show()
            if opened or slot.count():
                target=slot.itemAt(0).widget().sizeHint().height() if opened else 0
                self.changes[key]=(wrap.height(),target,header.progress,float(opened))
                header.setAccessibleDescription(tr("已展开" if opened else "已收起"))
        self.anim.setStartValue(0.)
        self.anim.setEndValue(1.)
        self.anim.setDuration(0 if reduced() else 215)
        self.anim.start()

    def progress(self,value):
        for name,(old,target,begin,end) in self.changes.items():
            header,wrap,_=self.sections[name]
            wrap.setFixedHeight(round(old+(target-old)*value))
            header.progress=begin+(end-begin)*value
            header.update()

    def finish(self):
        self.progress(1.)
        for name in self.changes:
            _,wrap,slot=self.sections[name]
            if self.active!=name and slot.count():
                old=slot.takeAt(0).widget()
                old.hide()
                old.deleteLater()
        self.changes={}
        self.adjust()
        if self.active:
            QTimer.singleShot(0,self,self.scroll_to_folder)

    def scroll_to_folder(self):
        if not self.active:
            return
        target=self.sections[self.active][0].y()
        bar=self.view.verticalScrollBar()
        if hasattr(self,"scroll_anim"):
            self.scroll_anim.stop()
        a=self.scroll_anim=QVariantAnimation(self)
        a.setStartValue(bar.value())
        a.setEndValue(min(target,bar.maximum()))
        a.setDuration(0 if reduced() else 215)
        a.setEasingCurve(_curve())
        a.valueChanged.connect(bar.setValue)
        a.start()

    def new(self,key=None):
        from .title_workshop import workshop
        workshop(self.ui.window(),art.template(key))

    def open(self,entry,copy=False):
        from .title_workshop import workshop
        try:
            workshop(self.ui.window(),self.catalog.load(entry),entry=None if copy else entry)
        except Exception as exc:
            self.ui.window().notify(str(exc))

    def ai(self,entry=None):
        dialog=AppDialog(self.window(),"用 AI 另做一版" if entry else "用 AI 制作标题",
            "描述想要的文字、画面和动效。助手会将新模板存入「我的模板」，供你预览后使用。",
            [Action("cancel","取消","cancel"),Action("send","发送给助手","primary",True)],
            item_title=entry["name"] if entry else None,input_text="",placeholder="例如，深蓝背景，白字逐字出现，配一声轻响")
        result,value=dialog.respond()
        dialog.deleteLater()
        if result!="send" or not value.strip():
            return
        prompt=tr("请用 title_create 创建一个可编辑的标题模板，保存到「我的模板」。只创建新模板，保留现有模板和时间线。")
        if entry:
            prompt+="\n"+tr("先用 title_read 读取参考模板，再以它为基础另做一版。")+" id="+entry["id"]+" digest="+entry["digest"]
        self.window().switch("assistant")
        self.ui.chat.submit(prompt+"\n"+value)

    def pick(self):
        paths,_=QFileDialog.getOpenFileNames(self,tr("选择 DogSC 标题模板（.dogsctitle）"),"","DogSC (*.dogsctitle)")
        if paths:
            self.import_files(paths)

    def import_files(self,paths):
        errors=[]
        latest=None
        for file in paths:
            try:
                header,t=tmpl.decode(art.bounded(file,art.MAX_SIZE))
                if header["scripts"] and decision(self.window(),"导入含脚本的模板？",
                    "此模板包含自定义网页动效。预览和使用时会运行其中的脚本，请只导入信任来源的文件。",
                    [Action("cancel","取消","cancel"),Action("confirm","信任并导入")],item_title=header["name"])!="confirm":
                    continue
                latest=self.catalog.save(t)
            except Exception as exc:
                errors.append(Path(file).name+" · "+str(exc))
        if latest:
            self.reload(True)
        if errors:
            self.window().notify("\n".join(errors))

    def remove(self,entry):
        if decision(self.window(),recycle_label("将模板移到废纸篓？"),
                    recycle_label("已添加到项目的标题会保留。清空废纸篓前可恢复模板文件。"),
                    [Action("cancel","取消","cancel"),Action("delete",recycle_label("移到废纸篓"),"destructive")],
                    item_title=entry["name"])=="delete":
            try:
                self.catalog.remove(entry)
                self.reload(True)
            except Exception as exc:
                self.window().notify(str(exc))

    def export(self,entry):
        name=re.sub(r'[\\/:*?"<>|]',"-",entry["name"])+".dogsctitle"
        path,_=QFileDialog.getSaveFileName(self,tr("导出模板…"),name,"DogSC (*.dogsctitle)")
        if path:
            try:
                self.catalog.load(entry)
                tmpl.write_file(Path(path),art.bounded(self.catalog.path(entry["id"]),art.MAX_SIZE))
            except Exception as exc:
                self.window().notify(str(exc))

    def highlight_drop(self,active):
        self.targeted=active
        self.sections[MINE][0].update()
        target=getattr(self,"import_button",None)
        if target and isValid(target):
            tone=ink.focus if active else ink.title
            target.setIcon(icon("download",15,tone))
            target.setStyleSheet("QPushButton{background:"+(ink.selection if active else ink.control)
                                 +";color:"+tone+";border-radius:9px;padding:0;font-size:12px;}")

    def dragEnterEvent(self,event):
        urls=event.mimeData().urls()
        if urls and all(u.isLocalFile() and u.toLocalFile().lower().endswith(".dogsctitle") for u in urls):
            self.highlight_drop(True)
            event.acceptProposedAction()

    def dragLeaveEvent(self,event):
        self.highlight_drop(False)

    def dropEvent(self,event):
        self.dragLeaveEvent(event)
        paths=[u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
        self.import_files(paths)
        event.acceptProposedAction()
