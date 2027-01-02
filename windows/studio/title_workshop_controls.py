"""Right column of TitleWorkshop, shared by new templates and occurrences."""
from __future__ import annotations

from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QLineEdit, QPlainTextEdit, QWidget, QSizePolicy

from . import title_design as art, title_templates as tmpl
from .color_palette import color_popover, parse_hex
from .segmented import Segments
from .parameters import ParameterSlider
from .theme import button, clear, col, ink, label, line, menu, panel, row, scroll, tool, tr
from .title_workshop import RATIOS, ratio_title, _icon


class Inspector(QWidget):
    def __init__(self,model):
        super().__init__()
        self.model=model
        self.setFixedWidth(292)
        self.body=col(self)
        self.previous=None
        self.pane=None

    def build(self,*,focus=False):
        m=self.model
        key=(m.show_sound,m.selected)
        offset=self.pane.verticalScrollBar().value() if key==self.previous and self.pane else 0
        self.previous=key
        if self.pane:
            self.pane.hide()
            self.pane.deleteLater()
            self.body.removeWidget(self.pane)
        if not hasattr(self,"tabs") or self.tab_layer!=bool(m.selected):
            clear(self.body)
            self.tab_layer=bool(m.selected)
            header=col(margin=(16,12,16,12))
            self.tabs=Segments([(False,"图层" if m.selected else "标题",""),(True,"音效","")],
                               m.show_sound,m.sound_tab)
            header.addWidget(self.tabs)
            self.body.addLayout(header)
        else:
            self.tabs.buttons[m.show_sound].setChecked(True)
        self.values={}
        self.first=None
        self.doc=panel()
        self.groups=col(self.doc,(16,2,16,20),14)
        self.form=None
        self.pane=scroll(self.doc)
        self.pane.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.body.addWidget(self.pane,1)
        if m.show_sound:
            self.sound()
        elif m.picked:
            self.layer(m.picked)
        else:
            self.scene()
        self.groups.addStretch()
        if offset:
            QTimer.singleShot(0,self.pane,lambda:self.pane.verticalScrollBar().setValue(offset))
        if self.first and focus:
            QTimer.singleShot(0,self.first,self.first.setFocus)

    def section(self,name,mark):
        if self.form is not None:
            self.groups.addWidget(line())
        self.form=col(gap=9)
        self.groups.addLayout(self.form)
        l=row(gap=6)
        l.addWidget(_icon(mark,15))
        l.addWidget(label(name,"section"),1)
        self.form.addLayout(l)

    def hint(self,text):
        w=label(text,"small")
        w.setWordWrap(True)
        self.form.addWidget(w)

    def setting(self,title):
        l=row(gap=6)
        name=label(title,"muted")
        name.setMinimumWidth(60)
        l.addWidget(name)
        self.form.addLayout(l)
        return l

    def update_key(self,obj,key,value,refresh=False):
        def change():
            if value is None:
                obj.pop(key,None)
            else:
                obj[key]=value
        self.model.modify(key,change,refresh=refresh)

    def toggle(self,title,checked,action):
        from .inspector import Switch
        l=self.setting(title)
        l.addStretch()
        b=Switch(bool(checked))
        b.setAccessibleName(tr(title))
        b.toggled.connect(action)
        l.addWidget(b)

    def option(self,title,current,options,choose):
        l=self.setting(title)
        l.addStretch()
        def show():
            menu(btn,[(name,lambda k=k:choose(k),"",current==k) for k,name in options.items()])
        btn=button(str(options.get(current,current)),show,role="secondary")
        btn.setAccessibleName(tr(title))
        btn.setFixedHeight(27)
        btn.setStyleSheet("padding:0 27px 0 9px;")
        arrow=_icon("chevronDown",12)
        arrow.setStyleSheet("padding:0")
        arrow.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        arrow.setParent(btn)
        arrow.move(btn.sizeHint().width()-20,8)
        l.addWidget(btn)

    def segments(self,options,value,choose):
        seg=Segments([(k,title,"") for k,title in options.items()],value,choose)
        self.form.addWidget(seg)
        return seg

    def text(self,title,key,value,limit,change,multi=False):
        lines=col(gap=5)
        caption=row()
        caption.addWidget(label(title,"muted"))
        caption.addStretch()
        counter=label("","small")
        caption.addWidget(counter)
        lines.addLayout(caption)
        field=QPlainTextEdit(value) if multi else QLineEdit(value)
        field.setStyleSheet("font-size:13px;border-radius:8px;padding:4px 9px;"
                            "background:"+ink.control+";border:none;")
        field.setAccessibleName(tr(title))
        field.setObjectName("title.workshop.field."+key)
        field.setProperty("accessibilityIdentifier","title.workshop.field."+key)
        field.counter,field.limit=counter,limit
        field.installEventFilter(self)
        if self.first is None:
            self.first=field
        def edit():
            value=field.toPlainText() if multi else field.text()
            if len(value)>limit:
                cursor=field.textCursor()
                cursor.setPosition(limit)
                cursor.movePosition(cursor.MoveOperation.End,cursor.MoveMode.KeepAnchor)
                cursor.removeSelectedText()
                return
            counter.setText(f"{len(value)}/{limit}" if field.hasFocus() else "")
            if multi:
                lines_count=round(field.document().size().height())
                field.setFixedHeight(30+18*min(4,max(0,lines_count-1)))
            change(value)
        if multi:
            field.setTabChangesFocus(True)
            field.setViewportMargins(0,0,0,0)
            field.document().setDocumentMargin(0)
            field.setFixedHeight(30+18*min(4,value.count("\n")))
            field.textChanged.connect(edit)
        else:
            field.setMaxLength(limit)
            field.setFixedHeight(30)
            field.textEdited.connect(edit)
        lines.addWidget(field)
        self.form.addLayout(lines)

    def eventFilter(self,obj,event):
        if event.type() in (QEvent.Type.FocusIn,QEvent.Type.FocusOut) and hasattr(obj,"counter"):
            value=obj.toPlainText() if isinstance(obj,QPlainTextEdit) else obj.text()
            obj.counter.setText(f"{len(value)}/{obj.limit}" if event.type()==QEvent.Type.FocusIn else "")
        return super().eventFilter(obj,event)

    def number(self,title,obj,key,default,lo=0.,hi=1.,suffix="%",apply=None,manual=None):
        l=self.setting(title)
        multiplier=100 if suffix=="%" else 1
        value=obj.get(key,default)
        scale=1000
        slider=ParameterSlider(round(lo*scale),round(hi*scale),round(value*scale),round(default*scale),None)
        slider.setSingleStep(10 if suffix=="%" else 100 if suffix=="s" else 1000)
        slider.setAccessibleName(tr(title))
        slider.setFixedHeight(28)
        slider.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed)
        l.addWidget(slider,1)
        field=QLineEdit()
        field.setFixedSize(65,25)
        field.setAlignment(Qt.AlignmentFlag.AlignRight)
        field.setAccessibleName(tr(title))
        field.setStyleSheet("min-height:0px;font-size:12px;padding:0 4px;font-weight:500;")
        l.addWidget(field)
        def display(n):
            slider.blockSignals(True)
            slider.setValue(round(n*scale))
            slider.blockSignals(False)
            if not field.hasFocus():
                field.setText((f"{n*multiplier:.2f}".rstrip("0").rstrip(".") if suffix=="s" else f"{n*multiplier:.0f}")+suffix)
        def write(n):
            if apply:
                apply(n)
            else:
                self.update_key(obj,key,n)
            display(n)
        def read():
            try:
                n=float(field.text().strip().removesuffix(suffix))/multiplier
                n=min(manual or hi,max(lo,n))
            except ValueError:
                n=obj.get(key,default)
            field.clearFocus()
            write(n)
        field.editingFinished.connect(read)
        slider.parameterChanged.connect(lambda v:write(v/scale))
        slider.resetRequested.connect(lambda:write(default))
        self.values[key]=display
        display(value)

    def sync_frame(self):
        if self.model.picked:
            for key in ("x","y","width","height"):
                if key in self.values:
                    self.values[key](self.model.picked[key])

    def color(self,title,obj,key,optional=True,none="原样"):
        l=self.setting(title)
        if key not in obj:
            l.addStretch()
            l.addWidget(label(none,"small"))
            initial="#FFFFFF" if key=="textColor" else "#145DCA"
            b=button("自定义",lambda:self.update_key(obj,key,initial,True))
            b.setStyleSheet("color:"+ink.focus+";")
            l.addWidget(b)
            return
        strip=QWidget()
        strip.setObjectName("titleColor")
        strip.setFixedHeight(30)
        strip.setStyleSheet("QWidget#titleColor{background:"+ink.textField+";border-radius:7px;}")
        bar=row(strip,(8,0,6,0),9)
        field=QLineEdit(obj[key])
        field.setAccessibleName(tr(title))
        field.setStyleSheet("font-size:13px;background:transparent;border:none;padding:0;")
        field.setMaxLength(7)
        field.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed)
        def draw(color):
            chip.setStyleSheet(f"background:{color};border-radius:5px;border:1px solid {ink.divider};padding:0;")
            field.setText(color)
        def apply(value):
            value=parse_hex(value) or obj[key]
            self.update_key(obj,key,value)
            draw(value)
        def pick():
            self.palette=color_popover(chip,title,obj[key],apply)
        chip=button("",pick)
        chip.setFixedSize(16,16)
        chip.setToolTip(tr("打开%@取色器").replace("%@",tr(title)))
        bar.addWidget(chip)
        bar.addWidget(field,1)
        draw(obj[key])
        field.editingFinished.connect(lambda:apply(field.text()))
        l.addWidget(strip,1)
        if optional:
            l.addWidget(tool("undo","恢复默认",lambda:self.update_key(obj,key,None,True),22,13))

    def picture(self,title,obj,key,clearable=True):
        from PySide6.QtWidgets import QFileDialog
        l=row(gap=8)
        if obj.get(key):
            image=QPixmap()
            image.loadFromData(self.model.draft["files"][obj[key]])
            thumb=label("")
            thumb.setPixmap(image.scaled(34,34,Qt.AspectRatioMode.KeepAspectRatio,Qt.TransformationMode.SmoothTransformation))
            l.addWidget(thumb)
        l.addWidget(label(title,"muted"))
        l.addStretch()
        def choose():
            self.model.pause()
            path=QFileDialog.getOpenFileName(self,tr("选取图片"),"",tr("图片")+" (*.png *.jpeg *.jpg *.webp *.bmp *.tiff *.heic)")[0]
            if path:
                self.model.modify(None,lambda:obj.update({key:art.picture(self.model.draft,path)}),refresh=True)
        l.addWidget(button("替换" if obj.get(key) else "选取图片",choose))
        if clearable and obj.get(key):
            l.addWidget(tool("undo","恢复默认",lambda:self.update_key(obj,key,None,True),22,13))
        self.form.addLayout(l)

    def layer(self,a):
        m=self.model
        back=button("返回标题设置",lambda:m.choose(None),"chevronLeft",size=11)
        back.setStyleSheet("color:"+ink.focus+";text-align:left;padding:0;")
        back.setFixedHeight(15)
        self.groups.addWidget(back)
        kind=a["kind"]
        self.section("文字" if kind=="text" else "图片" if kind=="image" else "形状",
                     kind if kind in ("text","image") else "shape")
        if kind=="text":
            def change(value):
                self.update_key(a,"text",value)
                m.layers()
            self.text("内容","title-"+a["id"],a["text"],160,change,True)
            self.segments(art.FONT,a["font"],lambda k:self.update_key(a,"font",k))
            self.option("字重",a["weight"],{i:str(i) for i in range(100,901,100)},
                        lambda k:self.update_key(a,"weight",k,True))
        if kind=="image":
            self.picture("替换图片",a,"asset",False)
        else:
            self.color("颜色",a,"color",False)
        if kind in ("box","image"):
            self.number("圆角",a,"radius",0.,0.,.5)
        self.section("布局","layout")
        self.number("水平",a,"x",.5)
        self.number("垂直",a,"y",.5)
        original=art.layer(kind)
        self.number("宽度",a,"width",original["width"],.002)
        self.number("高度",a,"height",original["height"],.002)
        self.number("旋转",a,"angle",0.,-180.,180.,"°")
        self.number("不透明度",a,"opacity",1.)
        self.section("动效","sparkle")
        self.option("入场",a["entrance"],{k:name for k,name in art.ENTRANCE.items() if k!="type" or kind=="text"},
                    lambda k:self.update_key(a,"entrance",k,True))
        c=m.clip
        seconds=c["timeOffset"]+c["timing"]["duration"]*c["playbackRate"]
        self.number("延迟",a,"delay",0.,0.,max(.01,seconds-.01),"s")
        if a["entrance"]!="still":
            self.number("入场时长",a,"enter",.42,0.,min(10.,max(1.,seconds)),"s")
        self.number("淡出时长",a,"exit",.25,0.,min(10.,max(1.,seconds)),"s")
        if a["delay"]>=seconds:
            self.hint("图层会在标题结束后出现，请提前入场或延长标题。")
        self.hint("选中时显示图层的最终位置。播放可查看完整动效。")


    def scene(self):
        m=self.model
        c=m.clip
        d=m.design
        style=d["style"]
        key=d.get("scene")
        scene=art.SCENES.get(key,{})
        keys=art.style_keys(key)
        if not m.replace:
            self.section("插入方式","layers")
            self.segments({False:"叠加画面",True:"主轨插入"},m.part["primary"],
                          lambda v:m.modify(None,lambda:tmpl.change_role(m.draft,v),refresh=True))
            floor=scene.get("duration",.25)
            n=c["timing"]["duration"]
            low=min(n,max(.15,(floor-c["timeOffset"])/c["playbackRate"]))
            self.number("时长",c["timing"],"duration",max(low,floor if key else 3.),low,max(15.,n),"s",
                        lambda v:m.modify("duration",lambda:tmpl.resize(m.part,v)),manual=600.)
            if key:
                self.hint("延长时保留原有的进出场节奏。")
        if scene:
            self.section(scene["name"],"text")
            props=art.unpack(c["properties"])
            for f in scene["fields"]:
                name=f["name"]
                def apply(value,f=f,name=name):
                    m.modify(name,lambda:c["properties"].update(art.pack({name:art.normalized(f,value)})))
                self.text(name,name,props.get(name,f["sample"]),f["limit"],apply,bool(f.get("multiline")))
            self.option("字体",style.get("font"),{None:"原始字体"}|art.FONT,
                        lambda v:self.update_key(style,"font",v,True))
            self.color("文字颜色",style,"textColor")
            if "badges" in keys:
                self.section("图像","image")
                for i,title in enumerate(("点赞","投币","收藏")):
                    self.picture(title,style["badges"],str(i))
            if "picture" in keys:
                photo=key in ("chapter","ending","rewind")
                self.section("画面来源" if photo else "图像","image")
                self.picture("背景图片" if photo else "头像" if key in ("profile","followMe") else "主角",style,"picture")
                if style.get("picture"):
                    self.segments({False:"填充",True:"完整显示"},style.get("fitPicture",False),
                                  lambda v:self.update_key(style,"fitPicture",v,True))
                    if not style.get("fitPicture"):
                        self.number("图像缩放",style,"pictureZoom",1.,1.,3.)
                        self.number("取景水平",style,"pictureX",.5)
                        self.number("取景垂直",style,"pictureY",.5)
                elif photo:
                    self.hint("叠加时使用下方正在播放的画面。" if key=="rewind" and not m.part["primary"]
                              else "插入时自动使用所在位置的画面。")
            if "noseX" in keys:
                self.number("鼻子水平",style,"noseX",.5)
                self.number("鼻子垂直",style,"noseY",.59)
                self.number("鼻子大小",style,"noseScale",1.,0.,2.)
            if "fromRight" in keys:
                self.toggle("从右侧入场",style["fromRight"],lambda v:self.update_key(style,"fromRight",v))
            if "accent" in keys:
                self.color("强调色",style,"accent")
            if "strength" in keys:
                self.number("震动强度" if key=="insolent" else "噪点强度",style,"strength",1.,0.,2.)
        if "background" in keys:
            self.section("背景","layout")
            self.color("背景颜色",style,"background",none="原样" if key else "透明")
            if not key and not style.get("background"):
                self.hint("透明区域在主轨中以黑色显示。" if m.part["primary"] else "方格代表透明区域，叠加时会露出原画面。")
        if d["layers"]:
            self.section("图层适配","layers")
            def fit(ratio):
                def change():
                    if ratio:
                        style["layerAspect"]=ratio
                    else:
                        for k in ("layerAspect","layerX","layerY"):
                            style.pop(k,None)
                m.modify(None,change,refresh=True)
            ratio=style.get("layerAspect")
            self.segments({False:"跟随画布",True:"保持比例"},bool(ratio),lambda v:fit(m.ratio if v else None))
            if ratio:
                options={None:"使用当前预览比例",**{n:k for k,n in RATIOS.items()}}
                options[ratio]=ratio_title(ratio)
                self.option("基准比例",ratio,options,lambda v:fit(v or m.ratio))
                if m.ratio<ratio-.001:
                    self.number("整体垂直",style,"layerY",.5)
                elif m.ratio>ratio+.001:
                    self.number("整体水平",style,"layerX",.5)
                self.hint("切换画幅时，新增图层按基准比例一起缩放，背景仍铺满画布。")
            else:
                self.hint("图层宽高和位置随画布调整。需要保留原构图时，选择「保持比例」。")

    def sound(self):
        from PySide6.QtWidgets import QFileDialog
        m=self.model
        c=m.clip
        sound=c.get("soundtrack")
        if m.replace and (m.replace.get("soundtrack") or {}).get("detached_group"):
            self.form=self.groups
            self.hint("声音已分离到音频轨")
            return
        self.section("标题音效","speaker")
        l=self.setting("音效")
        l.addStretch()
        source=sound and sound["path"]
        title=art.SCENES[source[7:]]["name"] if source and source.startswith("effect:") else "我的音效" if sound else "无"
        def choose(key=None,path=None):
            def change():
                if not key and not path:
                    c.pop("soundtrack",None)
                else:
                    bed=art.custom_sound(m.draft,path) if path else art.track("effect:"+key)
                    bed["volume"]=(sound or {}).get("volume",1.)
                    c["soundtrack"]=bed
            m.modify(None,change,refresh=True)
        def load():
            m.pause()
            path=QFileDialog.getOpenFileName(self,tr("选择音效文件…"),"",tr("音效")+" ("+
                                           " ".join("*."+x for x in art.AUDIO)+")")[0]
            if path:
                choose(path=path)
        def show():
            options=[("无",choose,"",not sound),("选择音效文件…",load)]
            for name,keys in art.FOLDERS.items():
                options.extend([None,(name,None)])
                for key in keys:
                    spec=art.SCENES[key]
                    options.append((tr(spec["name"])+"   "+tr(spec["sound"]),lambda k=key:choose(k),"",source=="effect:"+key))
            menu(b,options)
        b=button(title,show,role="secondary")
        b.setFixedHeight(27)
        l.addWidget(b)
        if sound:
            self.toggle("播放音效",not sound.get("isMuted"),lambda v:self.update_key(sound,"isMuted",not v,True))
            self.number("音量",sound,"volume",1.)
            self.form.addWidget(button("从头试听",lambda:m.play(True),"play"))
        self.hint("悬停预览始终静音。点击播放可试听，音效会随标题一起结束。")
