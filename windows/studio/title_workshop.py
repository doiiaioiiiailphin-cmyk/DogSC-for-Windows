"""TitleWorkshop and TitleWorkshopModel. Draft edits live outside the project."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from time import monotonic

from PySide6.QtCore import QBuffer, QIODevice, QSize, QRectF, Qt, QTimer, QUrl
from PySide6.QtGui import QImage, QIcon, QPainter, QPixmap, QShortcut
from PySide6.QtWidgets import QFileDialog, QGridLayout, QLineEdit, QWidget, QPushButton

from . import title_design as art, title_templates as tmpl
from .app_dialog import Action, DocumentSheet, decision
from .theme import button, clear, col, icon, ink, label, line, menu, panel, row, scroll, symbol, tool, tr, SeekSlider
from .button_surfaces import install
from .title_capture import can_capture, capture, frozen_image
from .title_stage import Stage


RATIOS={"16:9":16/9,"9:16":9/16,"1:1":1.,"4:3":4/3,"3:4":3/4}


def ratio_title(value):
    return next((k for k,n in RATIOS.items() if abs(n-value)<.001),f"{value:.3f}".rstrip("0").rstrip(".")+":1")


def stamp(t):
    cs=round(t*100)
    return f"{cs//6000:02d}:{cs//100%60:02d}.{cs%100:02d}"


def workshop(editor,draft,entry=None,**options):
    editor.monitor.pause()
    sheet=Workshop(editor,draft,entry,**options)
    sheet.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    sheet.open()
    return sheet


def capture_title(editor,items=None):
    try:
        editor.doc.flush_text()
        t=capture(editor.doc.data,items or editor.doc.selected(),editor.resources,editor.cache_dir)
        return workshop(editor,t)
    except Exception as e:
        editor.notify(str(e))


def edit_title(editor,item,focus=True):
    try:
        editor.doc.flush_text()
        art.ensure(not editor.doc.locked(item),"此轨道已锁定。")
        t=capture(editor.doc.data,[item],editor.resources,editor.cache_dir)
        return workshop(editor,t,replace=item,photo=frozen_image(item),focus=focus)
    except Exception as e:
        editor.notify(str(e))


def _icon(name,size=14,color=""):
    w=label("")
    w.setFixedSize(size,size)
    w.setPixmap(icon(name,size,color).pixmap(size,size))
    return w


def _strip(height,pad,gap):
    bar=QWidget()
    bar.setFixedHeight(height)
    return bar,row(bar,(pad,0,pad,0),gap)


class Workshop(DocumentSheet):
    def __init__(self,editor,draft,entry=None,*,replace=None,photo=None,focus=False):
        self.editor,self.entry,self.replace,self.photo=editor,entry,replace,photo
        title="编辑动态标题" if replace else "编辑模板" if entry else "新建模板"
        screen=editor.screen().availableGeometry()
        super().__init__(editor,title,min(972,max(742,screen.width()-66)),radius=16,fill=ink.sheet)
        self.setFixedHeight(min(682,max(478,screen.height()-116)))
        self.original,self.draft=draft,deepcopy(draft)
        self.single=tmpl.single(draft)
        self.selected=None
        self.ratio=self.project_ratio=min(20.,max(.05,editor.doc.data["width"]/editor.doc.data["height"]))
        self.show_sound=False
        self.playing=False
        self.audio=[]
        self.clock=QTimer(self)
        self.clock.setTimerType(Qt.TimerType.PreciseTimer)
        self.clock.setInterval(16)
        self.clock.timeout.connect(self.advance)
        self.show_pose=self.poster=True
        self.time=tmpl.poster(draft)
        self.undo_stack,self.redo_stack=[],[]
        self.last=None
        if self.single and not self.design.get("scene") and self.design["layers"]:
            self.selected=next((a["id"] for a in self.design["layers"] if a["kind"]=="text"),self.design["layers"][-1]["id"])

        body=col(self)
        bar,header=_strip(57,18,11)
        body.addWidget(bar)
        header.addWidget(_icon("text",18,ink.focus))
        header.addWidget(label(title,"title"))
        divider=line(True)
        divider.setFixedHeight(18)
        header.addWidget(divider)
        self.name=QLineEdit(draft["name"])
        self.name.setObjectName("title.workshop.name")
        self.name.setProperty("accessibilityIdentifier","title.workshop.name")
        self.name.setAccessibleName(tr("模板名称"))
        self.name.setPlaceholderText(tr("模板名称"))
        self.name.setFixedHeight(30)
        self.name.setMaximumWidth(300)
        self.name.setMaxLength(64)
        self.name.setStyleSheet("font-size:13px;font-weight:500;padding:0 9px;border-radius:8px;"
                               "background:"+ink.control+";border:none;")
        self.name.textEdited.connect(self.rename)
        header.addWidget(self.name,1)
        header.addStretch()
        self.undo=tool("undo","撤销",self.history,26,14)
        self.redo=tool("redo","重做",lambda:self.history(True),26,14)
        header.addWidget(self.undo)
        header.addWidget(self.redo)
        QShortcut("Ctrl+Z",self,activated=self.history)
        QShortcut("Ctrl+Shift+Z",self,activated=lambda:self.history(True))
        QShortcut("Ctrl+Y",self,activated=lambda:self.history(True))
        body.addWidget(line())
        middle=row()
        body.addLayout(middle,1)
        left=panel("tools")
        middle.addWidget(left,1)
        column=col(left)
        if self.single:
            toolbar,tools=_strip(45,16,6)
            column.addWidget(toolbar)
            tools.addWidget(self.top_button("文字","text",lambda:self.add("text")))
            tools.addWidget(self.top_button("图片","photoAdd",self.add_image))
            self.shape=self.top_button("形状","shape",self.select_shape,True)
            tools.addWidget(self.shape)
            self.stickers=self.top_button("贴图","stickers",self.select_sticker)
            tools.addWidget(self.stickers)
            tools.addStretch()
            self.aspect=self.top_button(ratio_title(self.ratio),"aspect",self.select_ratio,True)
            self.aspect.setToolTip(tr("切换预览比例，不更改项目画布"))
            tools.addWidget(self.aspect)
        else:
            column.addSpacing(16)
        self.stage=Stage(self)
        column.addWidget(self.stage,1)
        player,transport=_strip(43,17,9)
        column.addWidget(player)
        self.play_btn=tool("play","播放",self.toggle_play,26,14)
        transport.addWidget(self.play_btn)
        transport.addWidget(tool("replay","从头播放",lambda:self.play(True),26,14))
        from .parameters import ParameterSlider
        self.seek_bar=ParameterSlider(0,1000,0,0,None)
        self.seek_bar.setSingleStep(33)
        self.seek_bar.setAccessibleName(tr("播放位置"))
        self.seek_bar.valueChanged.connect(lambda n:self.seek(n/1000))
        transport.addWidget(self.seek_bar,1)
        self.time_label=label("","small")
        self.time_label.setMinimumWidth(130)
        self.time_label.setStyleSheet("font-family:Consolas;font-size:11px;")
        transport.addWidget(self.time_label)
        middle.addWidget(line(True))
        if self.single:
            self.sound_btn=tool("speaker","音效",lambda:self.sound_tab(not self.show_sound),26,14)
            transport.addWidget(self.sound_btn)
            column.addWidget(line())
            stack=panel()
            stack.setFixedHeight(135)
            column.addWidget(stack)
            self.stack=col(stack,(16,7,16,9),6)
            from .title_workshop_controls import Inspector
            self.controls=Inspector(self)
            middle.addWidget(self.controls)
        else:
            middle.addWidget(self.group_editor())
        body.addWidget(line())
        foot,actions=_strip(58,18,10)
        body.addWidget(foot)
        self.caption=tr("只更新当前片段，保留原有时长。" if replace else "已放入时间线的标题不受影响。" if entry
                        else "保存后可在所有项目的「我的模板」中使用。")
        self.notice=label(self.caption,"small")
        self.notice.setWordWrap(True)
        actions.addWidget(self.notice,1)
        actions.addWidget(install(button("取消",self.reject),"quiet"))
        self.also=install(button("另存为新模板",lambda:self.commit(True)),"quiet")
        if replace or entry:
            actions.addWidget(self.also)
        self.save=button("应用到此片段" if replace else "更新模板" if entry else "保存模板",self.commit,role="primary")
        self.save.setFixedHeight(32)
        self.save.setObjectName("primary")
        self.save.setProperty("accessibilityIdentifier","title.workshop.commit")
        self.save.setDefault(True)
        actions.addWidget(self.save)
        for b in self.findChildren(QPushButton):
            b.setAutoDefault(False)
        self.finished.connect(self.shutdown)
        self.setFocus()
        self.refresh(focus=focus)

    @property
    def part(self):
        return self.draft["motions"][0]

    @property
    def clip(self):
        return self.part["clip"]

    @property
    def design(self):
        return self.part["design"]

    @property
    def picked(self):
        return next((a for a in self.design["layers"] if a["id"]==self.selected),None)

    def top_button(self,title,mark,fn,arrow=False):
        b=button(title,fn,mark if mark!="stickers" else "",size=15)
        if mark=="stickers":
            from .drawing import shelf_symbol
            image=QPixmap(30,30)
            image.setDevicePixelRatio(2)
            image.fill(Qt.GlobalColor.transparent)
            with QPainter(image) as p:
                p.setRenderHint(QPainter.RenderHint.Antialiasing)
                shelf_symbol(p,mark,QRectF(0,0,15,15),0.,ink.body)
            b.setIcon(QIcon(image))
            b.setIconSize(QSize(15,15))
        b.setFixedHeight(28)
        if arrow:
            b.setStyleSheet("padding:0 20px 0 7px")
            arrow_icon=_icon("chevronDown",11)
            arrow_icon.setStyleSheet("padding:0")
            arrow_icon.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            arrow_icon.setParent(b)
            arrow_icon.move(b.sizeHint().width()-17,9)
        return install(b,"toolbarWide")

    def group_editor(self):
        body=panel()
        layout=col(body,16,12)
        layout.addWidget(label("模板内容","section"))
        text=label("插入后会还原为独立片段。可以在时间线逐项调整，再选中它们存为新模板。","small")
        text.setWordWrap(True)
        layout.addWidget(text)
        def part(c,mark,title):
            timing=c["timing"]
            b=button("",lambda:self.seek(timing["startTime"]+timing["duration"]/2),role="secondary")
            b.setFixedHeight(30)
            l=row(b,(6,0,6,0),6)
            l.addWidget(_icon(mark,15))
            l.addWidget(label(title[:14]),1)
            l.addWidget(label(stamp(timing["startTime"]),"small"))
            layout.addWidget(b)
        for m in self.draft["motions"]:
            part(m["clip"],"film" if m["primary"] else "sparkle",art.SCENES.get(m["clip"].get("titleSceneID"),{}).get("name","动效"))
        for s in self.draft["stickers"]:
            part(s,"text" if s.get("titleCard") else "image",s.get("titleCard",{}).get("text","图片"))
        for c in self.draft["sounds"]:
            part(c,"note","音效")
        layout.addStretch()
        pane=scroll(body)
        pane.setFixedWidth(265)
        return pane

    def layers(self):
        clear(self.stack)
        top=row(gap=5)
        self.stack.addLayout(top)
        top.addWidget(_icon("layers"))
        top.addWidget(label("图层","section"))
        items=self.design["layers"]
        top.addWidget(label(str(len(items)+int(bool(self.design.get("scene")))),"small"))
        top.addStretch()
        a=self.picked
        for title,mark,fn,enabled in (
            ("上移一层","layerUp",lambda:self.move_layer(1),a and a!=items[-1]),
            ("下移一层","layerDown",lambda:self.move_layer(-1),a and a!=items[0]),
            ("制作副本","duplicate",self.duplicate,a),("删除图层","trash",self.remove,a)):
            b=tool(mark,title,fn,26,14)
            b.setEnabled(bool(enabled))
            top.addWidget(b)
        content=panel()
        stack=col(content,gap=2)
        pane=scroll(content)
        self.stack.addWidget(pane,1)
        def layer_row(key,mark,title,detail):
            b=button("",lambda:self.choose(key))
            b.setAccessibleName(title)
            b.setFixedHeight(27)
            l=row(b,(9,0,9,0),7)
            active=key==self.selected and not self.show_sound
            color=ink.focus if active else ink.body
            l.addWidget(_icon(mark,14,color))
            text=label("")
            text.setText(text.fontMetrics().elidedText(title.replace("\n"," "),Qt.TextElideMode.ElideRight,max(150,self.width()-565)))
            l.addWidget(text,1)
            l.addWidget(label(detail,"small"))
            if active:
                b.setStyleSheet(f"QPushButton{{background:{ink.selection};border-radius:7px;}}QLabel{{color:{ink.focus};}}")
                QTimer.singleShot(0,pane,lambda:pane.ensureWidgetVisible(b,0,0))
            stack.addWidget(b)
        for a in reversed(items):
            title=a["text"].strip() or tr(art.KIND[a["kind"]])
            layer_row(a["id"],a["kind"] if a["kind"] in ("text","image") else "shape",title,art.ENTRANCE[a["entrance"]])
        scene=art.SCENES.get(self.design.get("scene"),{})
        layer_row(None,"layout",tr(scene.get("name","标题设置")),"主轨插入" if self.part["primary"] else "叠加画面")
        stack.addStretch()

    def refresh(self,*,focus=False):
        if self.single:
            self.layers()
            self.controls.build(focus=focus)
            sound=self.clip.get("soundtrack")
            symbol(self.sound_btn,"speaker" if sound and not sound.get("isMuted") else "speakerOff",
                   ink.focus if self.show_sound else ink.title)
        self.update_buttons()
        self.display()

    def update_buttons(self):
        self.undo.setEnabled(bool(self.undo_stack))
        self.redo.setEnabled(bool(self.redo_stack))
        for b in (self.also,self.save):
            b.setEnabled(bool(self.draft["name"].strip()))

    def problem(self,error=None):
        self.notice.setText(error or self.caption)
        self.notice.setToolTip(error or "")
        self.notice.setStyleSheet(f"color:{ink.signal if error else ink.secondary};font-size:11px;")

    def rename(self,name):
        self.modify("name",lambda:self.draft.update(name=name))

    def modify(self,key,fn,*,refresh=False):
        before=deepcopy(self.draft),self.selected
        try:
            fn()
            keep=tmpl.references(self.draft)
            self.draft["files"]={k:v for k,v in self.draft["files"].items() if k in keep}
        except Exception as exc:
            self.draft,self.selected=before
            self.refresh()
            self.problem(str(exc))
            return
        if before[0]==self.draft:
            return
        now=monotonic()
        if not key or not self.last or self.last[0]!=key or (key!="frame" and now-self.last[1]>=.55):
            self.undo_stack.append(before)
            seen=set(self.draft["files"])
            total=0
            for i,(draft,_) in enumerate(reversed(self.undo_stack)):
                for name,value in draft["files"].items():
                    if name not in seen:
                        total+=len(value)
                        seen.add(name)
                if i>=60 or total>art.MAX_SIZE:
                    del self.undo_stack[:len(self.undo_stack)-i]
                    break
        self.last=key,now
        self.redo_stack.clear()
        self.pause()
        self.show_pose=True
        self.time=tmpl.poster(self.draft) if self.poster else min(self.time,tmpl.duration(self.draft))
        self.problem()
        if refresh:
            self.refresh()
        else:
            self.update_buttons()
            self.display()

    def history(self,redo=False):
        prior,nxt=(self.redo_stack,self.undo_stack) if redo else (self.undo_stack,self.redo_stack)
        if prior:
            self.pause()
            nxt.append((self.draft,self.selected))
            self.draft,self.selected=prior.pop()
            self.last=None
            self.name.setText(self.draft["name"])
            self.show_pose=True
            self.time=tmpl.poster(self.draft) if self.poster else min(self.time,tmpl.duration(self.draft))
            self.problem()
            self.refresh()

    def choose(self,key,focus=False):
        self.pause()
        self.last=None
        self.show_pose=True
        self.selected=key
        self.show_sound=False
        self.refresh(focus=focus)

    def sound_tab(self,value):
        self.show_sound=value
        self.refresh()

    def set_frame(self,a):
        self.modify("frame",lambda:self.picked.update(a))
        self.controls.sync_frame()

    def end_frame(self):
        self.last=None

    def select_ratio(self):
        def use(value):
            self.ratio=value
            self.aspect.setText(ratio_title(value))
            self.refresh()
        menu(self.aspect,[("项目比例",lambda:use(self.project_ratio)),None]+[
            (title,lambda n=n:use(n),"",abs(n-self.ratio)<.001) for title,n in RATIOS.items()])

    def select_shape(self):
        menu(self.shape,[(art.KIND[k],lambda k=k:self.add(k)) for k in ("box","ellipse","line","arrow","star","heart")])

    def add_image(self):
        self.pause()
        path=QFileDialog.getOpenFileName(self,tr("选取图片"),"",tr("图片")+" (*.png *.jpeg *.jpg *.bmp *.webp *.tif *.tiff *.heic)")[0]
        if path:
            self.add("image",path=path)

    def add(self,kind,*,path=None,copy=None,png=None,style=None):
        a=deepcopy(copy or art.layer(kind))
        def insert():
            layers=self.design["layers"]
            art.ensure(len(layers)<32,art.LARGE)
            if path:
                a["asset"]=art.picture(self.draft,path)
            elif png:
                a["asset"]=art.add_data(self.draft,png,"png")
            if style:
                a.update(style)
            if copy:
                a.update(id=art.identifier(),x=min(.95,a["x"]+.04),y=min(.95,a["y"]+.05))
            elif kind in ("image","text"):
                others=[b for b in layers if b["kind"] in ("text","image")]
                a["y"]=next((y for y in (.5,.72,.28,.84,.16,.62,.38)
                    if a["height"]/2<y<1-a["height"]/2 and all(abs(b["y"]-y)>(a["height"]+b["height"])/2+.02 for b in others)),a["y"])
            layers.insert(0 if kind in ("box","ellipse") and not copy else len(layers),a)
        self.modify(None,insert)
        if a in self.design["layers"]:
            self.choose(a["id"],focus=kind=="text")

    def duplicate(self):
        if a:=self.picked:
            self.add(a["kind"],copy=a)

    def move_layer(self,n):
        def swap():
            items=self.design["layers"]
            i=items.index(self.picked)
            if 0<=i+n<len(items):
                items[i],items[i+n]=items[i+n],items[i]
        self.modify(None,swap,refresh=True)

    def remove(self):
        if a:=self.picked:
            self.modify(None,lambda:self.design["layers"].remove(a))
            self.choose(None)

    def select_sticker(self):
        from engine.ink import thumbnail
        from .ink_library import items
        from .ink_shelf import PersonalStickers
        from .popover import EditorPopover
        content=QWidget()
        content.setFixedSize(302,320)
        body=col(content,14,10)
        body.addWidget(label("贴图","section"))
        tiles=panel()
        grid=QGridLayout(tiles)
        grid.setSpacing(5)
        grid.setContentsMargins(0,0,0,0)
        body.addWidget(scroll(tiles))
        gallery=PersonalStickers(self.editor.host.data).imports()|items()
        def image(item,pixels):
            if item.get("path"):
                return QImage(item["path"])
            return thumbnail(item["design"],item["width"],pixels)
        def pick(item):
            popup.close()
            if item.get("path"):
                self.add("image",path=item["path"])
                return
            png=QBuffer()
            png.open(QIODevice.OpenModeFlag.WriteOnly)
            image(item,1280).save(png,"PNG")
            motion=item["design"]["motion"]
            style=dict(radius=0,enter=motion.get("duration",.42))
            if motion.get("kind") in ("arrow","loopArrow","underline","marker"):
                style["entrance"]="wipe"
            self.add("image",png=bytes(png.data()),style=style)
        for i,item in enumerate(gallery.values()):
            b=button("",lambda item=item:pick(item),role="secondary")
            b.setIcon(QIcon(QPixmap.fromImage(image(item,160))))
            b.setIconSize(QSize(62,40))
            b.setFixedHeight(58)
            b.setToolTip(item["title"])
            b.setAccessibleName(item["title"])
            grid.addWidget(b,i//3,i%3)
        popup=EditorPopover(self.stickers,content,edge="top",animates_entrance=True)
        popup.popup()


    def display(self):
        end=tmpl.duration(self.draft)
        self.seek_bar.blockSignals(True)
        self.seek_bar.setRange(0,round(end*1000))
        self.seek_bar.setValue(round(self.time*1000))
        self.seek_bar.blockSignals(False)
        self.time_label.setText(stamp(self.time)+" / "+stamp(end))
        self.stage.refresh()

    def seek(self,seconds):
        self.pause()
        self.poster=self.show_pose=False
        self.time=min(tmpl.duration(self.draft),max(0.,seconds))
        self.display()

    def toggle_play(self):
        if self.playing:
            self.pause()
        else:
            self.play()

    def play(self,restart=False):
        self.pause()
        if self.poster or restart or self.time>=tmpl.duration(self.draft)-.035:
            self.time=0.
        self.poster=self.show_pose=False
        self.playing=True
        symbol(self.play_btn,"pause")
        self.play_btn.setToolTip(tr("暂停"))
        self.play_btn.setAccessibleName(tr("暂停"))
        for m in self.draft["motions"]:
            if bed:=m["clip"].get("soundtrack"):
                self.cue(m["clip"],bed)
        for c in self.draft["sounds"]:
            self.cue(c,c)
        self.zero=monotonic()-self.time
        self.clock.start()
        self.advance()

    def cue(self,clip,sound):
        if sound.get("isMuted") or not sound.get("volume",1):
            return
        start=clip["timing"]["startTime"]
        end=start+clip["timing"]["duration"]
        if end<=self.time:
            return
        from PySide6.QtMultimedia import QMediaPlayer, QAudioOutput
        key=sound.get("path") or sound["sourcePath"]
        player=QMediaPlayer(self)
        output=QAudioOutput(player)
        player.setAudioOutput(output)
        if key.startswith("effect:"):
            file=art.scene_root(self.editor.resources)/"Sounds"/(key[7:]+".m4a")
            player.setSource(QUrl.fromLocalFile(str(file.resolve())))
        else:
            buffer=QBuffer(player)
            buffer.setData(self.draft["files"][key])
            buffer.open(QIODevice.OpenModeFlag.ReadOnly)
            player.setSourceDevice(buffer,QUrl(key))
        player.setPlaybackRate(clip.get("playbackRate",1.))
        self.audio.append(dict(player=player,output=output,start=start,end=end,sound=sound,
                               offset=clip.get("sourceStart",clip.get("timeOffset",0.)),active=False))

    def advance(self):
        end=tmpl.duration(self.draft)
        self.time=min(end,max(0.,monotonic()-self.zero))
        for cue in self.audio:
            p,s=cue["player"],cue["sound"]
            elapsed=self.time-cue["start"]
            left=cue["end"]-self.time
            if left<=0.:
                if cue["active"]:
                    p.stop()
                    cue["active"]=False
                continue
            if elapsed>=0.:
                fade=min(1.,elapsed/max(.001,s.get("fadeIn",0.)),left/max(.001,s.get("fadeOut",0.)))
                cue["output"].setVolume(min(1.,fade*s.get("volume",1.)))
                if not cue["active"]:
                    p.setPosition(round((elapsed*p.playbackRate()+cue["offset"])*1000))
                    p.play()
                    cue["active"]=True
        if self.time>=end:
            self.pause()
        self.display()

    def pause(self):
        if self.playing:
            self.playing=False
            self.clock.stop()
            symbol(self.play_btn,"play")
            self.play_btn.setToolTip(tr("播放"))
            self.play_btn.setAccessibleName(tr("播放"))
            for cue in self.audio:
                cue["player"].stop()
                cue["player"].deleteLater()
            self.audio=[]
            self.stage.update()

    def shutdown(self,*args):
        self.pause()
        self.stage.shutdown()

    def reject(self):
        self.pause()
        if self.original!=self.draft and decision(self,"放弃本次修改？","关闭后，未保存的标题修改会丢失。",
            [Action("stay","继续编辑","cancel"),Action("discard","放弃修改","primary")])!="discard":
            return
        super().reject()

    def commit(self,copy=False):
        self.pause()
        editor=self.editor
        try:
            tmpl.validate(self.draft)
            if self.replace and not copy:
                from .title_scenes import insert
                insert(editor,self.draft,self.replace["start"],replace=self.replace,photo=self.photo)
            else:
                tmpl.Library(editor.host.data).save(self.draft,None if copy else self.entry)
                editor.switch("titles")
                editor.library.title_shelf.reload(True)
            self.accept()
        except Exception as exc:
            self.problem(str(exc))
