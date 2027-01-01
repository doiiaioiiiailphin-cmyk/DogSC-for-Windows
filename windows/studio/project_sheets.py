"""NewProjectSheet, EditFolderSheet and the original 4 × 2 badge picker."""
from uuid import uuid4
from PySide6.QtCore import Qt, QRectF, QPointF, QEvent, QAbstractAnimation
from PySide6.QtGui import QColor, QImageReader, QPainter, QFontMetrics, QLinearGradient
from PySide6.QtWidgets import QApplication, QFileDialog, QScrollArea, QWidget, QAbstractButton
from . import projects, jobs
from .theme import tr, ink, glyph, line, font
from .project_widgets import Sheet, button, label, search, field
from .project_art import PALETTE, COLORS, GROUPS, BADGES, BADGE_NAMES, block, HAND, divider, selection_wash
from .segmented import Segments
from .inspector import Switch


def control_well():
    return "#2e2e2e" if ink.dark else "#f2f2f2"


def segments(parent, choices, initial, callback, rect):
    control=Segments([(key,name,None) for key,name in choices],initial,callback)
    for item in control.buttons.values():
        item.setToolTip("")
    control.setParent(parent)
    control.setFixedHeight(rect[3])
    control.setGeometry(*rect)
    return control


class EdgeSwitch(Switch):
    """LibrarySheets uses the small system switch, not SkySwitchTrack."""
    def __init__(self, checked):
        super().__init__(checked)
        self.setFixedSize(32,18)

    def _position(self):
        if self.film.state()!=QAbstractAnimation.State.Running:
            return float(self.isChecked())
        # Follow the actual thumb in the existing SwiftUI film. In the light
        # plate its red channel separates the white grip from both tracks.
        frame=self.film.frame(False)
        xs=[x for x in range(frame.width()) if frame.pixelColor(x,frame.height()//2).red()>180]
        if not xs:
            return float(self.isChecked())
        center=(xs[0]+xs[-1]+1)*.5*35/frame.width()
        return max(0.,min(1.,(center-11)/13))

    def paintEvent(self,event):
        t=self._position()
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            if not self.isEnabled():
                p.setOpacity(.48)
            track=QRectF(0,0,32,18)
            block(p,track,"#393939" if ink.dark else "#e5e5e5",9)
            block(p,track.adjusted(.5,.5,-.5,-.5),"transparent",8.5,
                  "#35ffffff" if ink.dark else "#0d000000")
            on=QLinearGradient(0,0,0,18)
            # Sampled at pixel centres along the 18 pt track in both appearances.
            for row,light,dark in [(0,"#0073f1","#3a84d4"),(1,"#017afc","#146ecd"),
                                   (6,"#0c81ff","#1571d4"),(9,"#1485ff","#1674d9"),
                                   (16,"#258dfc","#177ae4"),(17,"#268cf7","#3c8fe9")]:
                tone=QColor(dark if ink.dark else light)
                tone.setAlphaF(t)
                on.setColorAt((row+.5)/track.height(),tone)
            block(p,track,on,9)
            knob=QRectF(1+14*t,1,16,16)
            block(p,knob.adjusted(-.5,0,.5,1),"#26000000",8.5)
            block(p,knob,"#c8c8c8" if ink.dark else "white",8)


class RemoveFolder(Sheet):
    """The library uses a native two-button alert rather than AppDialogCard."""
    def __init__(self,owner,folder):
        message="项目会保留在「全部项目」中，磁盘上的文件不会移动或删除。"
        super().__init__(owner,260,139)
        self.folder=folder
        b=self.box
        fill,edge,cancel,remove,red=(
            ("#303032","#505052","#464648","#673739","#ff6961") if ink.dark else
            ("#f2f2f3","#ffffff","#e1e1e2","#f6c4c5","#ff3028"))
        b.setStyleSheet(f"QWidget#projectSheet{{background:{fill};border:1px solid {edge};border-radius:25px;}}")
        label(b,"移除文件夹？",13,True).setGeometry(22,17,216,21)
        body=label(b,message,13)
        body.setText(tr(message).replace("，","，\n"))
        body.setStyleSheet(body.styleSheet()+"font-weight:400;")
        body.setWordWrap(True)
        body.ensurePolished()
        height=36 if ink.language=="zh" else max(36,body.heightForWidth(216))
        body.setGeometry(22,44,216,height)
        b.resize(260,103+height)
        self.cancel=button(b,"取消",self.dismiss,bg=cancel,radius=14)
        self.cancel.setGeometry(16,b.height()-44,110,28)
        self.ok=button(b,"移除",self.remove,bg=remove,color=red,radius=14)
        self.ok.setGeometry(134,b.height()-44,110,28)
        self.present(self.cancel)

    def keyPressEvent(self,event):
        if event.key() in (Qt.Key.Key_Return,Qt.Key.Key_Enter) and not self.ok.hasFocus():
            self.dismiss()
        else:
            super().keyPressEvent(event)

    def restore_into(self,owner):
        RemoveFolder(owner,self.folder)

    def remove(self):
        self.dismiss()
        self.owner.confirm_remove_folder(self.folder)


class NewProject(Sheet):
    def __init__(self,owner):
        super().__init__(owner,455,328)
        b=self.box
        self.folder=owner.folder_id
        label(b,"新建项目",19,True).setGeometry(24,20,405,26)
        self.name=field(b,"未命名项目",bg=control_well())
        self.name.setGeometry(24,66,407,38)
        gap=66 if ink.language=="zh" else 99
        for i,title in enumerate(("画面比例","帧率")):
            label(b,title).setGeometry(24,122+44*i,gap,30)
        self.ratio=segments(b,[(r,r) for r in projects.RATIOS],"适应",lambda k:None,(24+gap,123,407-gap,30))
        self.rate=segments(b,[(30,"30 FPS"),(60,"60 FPS")],60,lambda k:None,(24+gap,167,407-gap,30))
        path=str(owner.host.recordings)
        location=label(b,"",color=ink.secondary)
        location.setGeometry(47,212,383,24)
        location.ensurePolished()
        location.setText(location.fontMetrics().elidedText(path,Qt.TextElideMode.ElideMiddle,379))
        mark=label(b,"")
        from .theme import icon
        mark.setPixmap(icon("folder",16,ink.secondary).pixmap(16,16))
        mark.setGeometry(24,216,16,16)
        self.error=label(b,"",12,color=ink.signal)
        self.error.setGeometry(24,237,405,18)
        self.rule=line()
        self.rule.setParent(b)
        self.rule.setStyleSheet(f"background:{divider(True)};border:none;")
        self.rule.setGeometry(24,251,407,1)
        width=54 if ink.language=="zh" else 76
        self.cancel=button(b,"取消",self.dismiss)
        self.cancel.setGeometry(431-width-17-self.cancel.sizeHint().width(),271,self.cancel.sizeHint().width(),33)
        from .assistant_setup import ActivityRing
        self.spinner=ActivityRing(16,parent=b)
        self.spinner.move(24,279)
        self.spinner.hide()
        self.ok=button(b,"创建",self.create,primary=True)
        self.ok.setGeometry(431-width,271,width,33)
        self.name.returnPressed.connect(self.ok.click)
        self.present(self.name)

    def restore_into(self,owner):
        sheet=NewProject(owner)
        sheet.name.setText(self.name.text())
        sheet.name.setCursorPosition(self.name.cursorPosition())
        sheet.ratio.buttons[self.ratio.selected].setChecked(True)
        sheet.rate.buttons[self.rate.selected].setChecked(True)
        sheet.error.setText(self.error.text())
        sheet.error.setToolTip(self.error.toolTip())
        sheet.rule.move(self.rule.pos())

    def create(self):
        if self.busy or not self.owner.host.project_available():
            return
        self.busy=True
        self.error.clear()
        self.error.setToolTip("")
        self.spinner.show()
        self.box.setEnabled(False)
        title=self.name.text().strip() or tr("未命名项目")
        ratio,fps=self.ratio.selected,self.rate.selected
        root=self.owner.host.recordings

        def complete(file):
            self.busy=False
            self.owner.index.assign([file],self.folder)
            self.dismiss()
            self.owner.open_project(file)

        def failed(exc):
            self.busy=False
            self.spinner.hide()
            self.box.setEnabled(True)
            self.error.setText(str(exc))
            self.error.setToolTip(str(exc))
            self.rule.move(24,257)
            self.name.setFocus()

        jobs.Job(lambda progress,cancel:projects.create(root,title,ratio,fps,cancel=cancel),complete,failed)


class TileButton(QAbstractButton):
    def __init__(self,editor,group,key,tip,rect,callback,parent=None):
        super().__init__(parent or editor.box)
        self.editor,self.group,self.key=editor,group,key
        if group in ("sticker","badge"):
            self.setToolTip(tip)
        self.setAccessibleName(tip)
        self.setGeometry(*rect)
        self.setCursor(HAND)
        self.clicked.connect(lambda:callback(key))

    def paintEvent(self,event):
        s=self.editor
        key=self.key
        rect=QRectF(self.rect())
        with QPainter(self) as p:
            p.setRenderHints(QPainter.RenderHint.Antialiasing|QPainter.RenderHint.SmoothPixmapTransform)
            if self.group=="tint":
                if s.item["tint"]==key:
                    block(p,rect.adjusted(1,1,-1,-1),"transparent",13,ink.focus)
                    block(p,rect.adjusted(4,4,-4,-4),PALETTE[key][0],10)
                    glyph(p,"check",QRectF(5.5,5.5,17,17),"white")
                else:
                    block(p,rect.adjusted(4,4,-4,-4),PALETTE[key][0],10)
                return
            if self.group=="picker":
                if not self.isEnabled():
                    p.setOpacity(.45)
                block(p,rect,("#2c3238" if ink.dark else "#e8eff9") if s.popup.isVisible() else control_well(),8)
                s.draw_badge(p,s.item["badge"],QRectF(8,5,18,18))
                p.setPen(QColor(ink.title))
                p.setFont(font(12))
                p.drawText(rect.adjusted(31,0,-17,0),Qt.AlignmentFlag.AlignCenter,tr("角标"))
                glyph(p,"chevronDown",QRectF(self.width()-17,8,12,12),ink.secondary)
                return
            selected=s.item[self.group]==key and (self.group=="badge" or not s.has_photo())
            if selected:
                stroke=1.25 if self.group=="badge" else 1.5
                inset=stroke/2
                block(p,rect.adjusted(inset,inset,-inset,-inset),selection_wash(),8-inset,ink.focus,stroke)
            elif self.group=="badge" and self.underMouse():
                block(p,rect,control_well(),8)
            if self.group=="badge":
                s.draw_badge(p,key,QRectF(5.5,5.5,21,21))
            else:
                s.art.paint_mark(p,"subject",key,QRectF(7,5,37,37))

    def enterEvent(self,e):
        self.update()
    def leaveEvent(self,e):
        self.update()


class Preview(QWidget):
    def __init__(self,editor):
        super().__init__(editor.box)
        self.editor=editor
        self.setGeometry(24,69,255,212)

    def paintEvent(self,e):
        from ui_motion import reduced
        s=self.editor
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            block(p,QRectF(self.rect()),control_well(),14)
            s.art.draw(p,QPointF(127.5,106),201,s.item,0. if reduced() else 1.,s.owner.sample(s.item["id"]),s.photo)


class BadgePopup(QWidget):
    def paintEvent(self,event):
        from .popover import outline
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.fillPath(outline(self.width(),self.height(),"top",self.width()/2),
                       QColor("#373737" if ink.dark else "#F6F6F6"))


class FolderSheet(Sheet):
    def __init__(self,owner,folder=None):
        super().__init__(owner,711,516)
        self.art=owner.art
        self.item=dict(folder or projects.folder())
        self.photo=None
        self.group="全部"
        b=self.box
        label(b,"编辑文件夹" if folder else "新建文件夹",18,True).setGeometry(24,21,500,30)
        button(b,"",self.dismiss,"close",bg=control_well(),radius=13,tip="关闭").setGeometry(660,24,27,27)
        self.preview=Preview(self)
        self.name=field(b,"文件夹名称",left=0,size=15,bold=True,bg="transparent")
        self.name.setText(self.item["name"])
        self.name.setGeometry(22,290,257,27)
        self.divider(24,329,255)
        for i,color in enumerate(COLORS):
            TileButton(self,"tint",i,tr(color),(26+32*i,341,28,28),lambda k:self.change(tint=k))
        self.edge=label(b,"白边")
        self.edge.setGeometry(24,380,99,28)
        self.switch=EdgeSwitch(self.item["whiteEdge"])
        self.switch.setParent(b)
        self.switch.move(58 if ink.language=="zh" else 84,385)
        self.switch.setAccessibleName(tr("白边"))
        self.switch.toggled.connect(lambda v:self.change(whiteEdge=v))
        from .popover import ARROW
        picker_width=max(80,54+QFontMetrics(font(12)).horizontalAdvance(tr("角标")))
        self.popup=BadgePopup(b)
        self.popup.setGeometry(279-picker_width//2-78,420-ARROW,156,84+ARROW)
        self.popup.setObjectName("badgePopup")
        self.popup.hide()
        for i,key in enumerate(BADGES):
            TileButton(self,"badge",key,tr(BADGE_NAMES[i]),(8+36*(i%4),8+ARROW+36*(i//4),32,32),self.set_badge,self.popup)
        self.picker=TileButton(self,"picker","",tr("角标"),(279-picker_width,380,picker_width,28),lambda _:self.toggle_badge())
        self.tabs=segments(b,enumerate(("图标贴纸","我的图片","整面封面")),self.tab(),self.change_tab,(307,69,380,32))
        self.filter=search(b,"搜索图标",bg=control_well())
        self.filter.setGeometry(307,114,380,33)
        self.filter.textChanged.connect(self.populate)
        self.groups=[]
        x=305
        for name in GROUPS:
            w=QFontMetrics(font(13)).horizontalAdvance(tr(name))+2
            btn=button(b,name,lambda n=name:self.set_group(n))
            btn.setGeometry(x,155,w,24)
            self.groups.append(btn)
            x+=w+(13 if ink.language=="zh" else 6)
        self.scroll=QScrollArea(b)
        self.scroll.setGeometry(307,189,380,204)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setStyleSheet(f"""QScrollArea{{border:none;background:transparent}}
            QScrollBar:vertical{{width:10px;background:transparent}}QScrollBar::handle:vertical{{background:{'#6d6d6d' if ink.dark else '#c2c2c2'};margin:0 1px;min-height:18px;border-radius:4px}}
            QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical{{height:0}}""")
        self.grid=QWidget()
        self.scroll.setWidget(self.grid)
        self.grid.setAutoFillBackground(False)
        self.scroll.viewport().setAutoFillBackground(False)
        self.buttons=[TileButton(self,"sticker",key,asset["name"],(0,0,50,46),self.choose_sticker,self.grid)
                      for key,asset in self.art.motifs.items()]
        self.upload=button(b,"",self.choose,bg=control_well(),radius=14)
        self.upload.setGeometry(307,114,380,281)
        self.photo_label=label(self.upload,"")
        self.photo_label.setGeometry(0,153,380,27)
        self.photo_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        from .theme import icon
        pic=label(self.upload,"")
        pic.setPixmap(icon("photoAdd",38,ink.title).pixmap(38,38))
        pic.setGeometry(171,101,38,38)
        select=button(b,"选取图片",self.choose,"image",spacing=7,color=ink.body)
        select.setGeometry(307,400,select.sizeHint().width(),26)
        paste=button(b,"粘贴图片",self.paste,color=ink.body)
        paste.setGeometry(687-paste.sizeHint().width(),400,paste.sizeHint().width(),26)
        self.error=label(b,"",12,color=ink.signal)
        self.error.setGeometry(24,412,261,23)
        self.divider(24,440,663)
        reset=button(b,"恢复默认",self.reset,"replay",spacing=7)
        reset.setGeometry(24,459,reset.sizeHint().width(),33)
        cancel=button(b,"取消",self.dismiss)
        cancel.setGeometry((622 if ink.language=="en" else 633)-18-cancel.sizeHint().width(),459,cancel.sizeHint().width(),33)
        self.ok=button(b,"完成",self.save,primary=True)
        self.ok.setGeometry(622 if ink.language=="en" else 633,459,65 if ink.language=="en" else 54,33)
        self.name.textChanged.connect(lambda s:self.ok.setEnabled(bool(s.strip())))
        self.name.returnPressed.connect(self.ok.click)
        self.ok.setEnabled(bool(self.name.text().strip()))
        self.change()
        self.set_group(self.group)
        self.change_tab(self.tab())
        self.present(self.name if not folder else self)

    def restore_into(self,owner):
        original=next((f for f in owner.index.folders if f["id"]==self.item["id"]),None)
        sheet=FolderSheet(owner,original)
        sheet.item=dict(self.item)
        sheet.photo=self.photo
        sheet.name.setText(self.name.text())
        sheet.name.setCursorPosition(self.name.cursorPosition())
        sheet.tabs.buttons[self.tabs.selected].click()
        sheet.switch.setChecked(self.switch.isChecked())
        sheet.set_group(self.group)
        sheet.filter.setText(self.filter.text())
        sheet.scroll.verticalScrollBar().setValue(self.scroll.verticalScrollBar().value())
        sheet.error.setText(self.error.text())
        sheet.error.setToolTip(self.error.toolTip())
        sheet.change()
        if self.filter.hasFocus():
            sheet.filter.setFocus()
        elif self.name.hasFocus():
            sheet.name.setFocus()

    def divider(self,x,y,w):
        rule=line()
        rule.setParent(self.box)
        rule.setStyleSheet(f"background:{divider(True)};border:none;")
        rule.setGeometry(x,y,w,1)

    def has_photo(self):
        return self.photo is not None or bool(self.item.get("photograph"))

    def tab(self):
        return (2 if self.item["fillsCover"] else 1) if self.has_photo() else 0

    def change(self,**kwargs):
        self.item.update(kwargs)
        if self.item["fillsCover"]:
            self.close_badge()
        self.picker.setAccessibleDescription(tr(BADGE_NAMES[BADGES.index(self.item["badge"])]) if self.item["badge"] in BADGES else tr("无角标"))
        for widget in (self.picker,self.switch,self.edge):
            widget.setEnabled(not self.item["fillsCover"])
        self.edge.setStyleSheet(f"background:transparent;color:{ink.dim if self.item['fillsCover'] else ink.title};font-size:13px;")
        self.picker.update()
        self.grid.update()
        self.box.update()
        self.preview.update()

    def choose_sticker(self,key):
        self.photo=None
        self.change(sticker=key,photograph=None,fillsCover=False)

    def change_tab(self,key):
        self.close_badge()
        if self.has_photo():
            self.change(fillsCover=key==2)
        self.photo_label.setText(tr("用图片铺满文件夹封面" if key==2 else "用自己的图片作为图标"))
        self.upload.setVisible(key!=0)
        for widget in [self.scroll,self.filter,*self.groups]:
            widget.setVisible(key==0)

    def set_group(self,group):
        self.group=group
        for key,w in zip(GROUPS,self.groups):
            w.setStyleSheet(f"QPushButton{{color:{ink.focus if key==group else ink.secondary};border:none;background:transparent;padding:0;font-size:13px;font-weight:500;}}")
        self.populate()

    def populate(self,*args):
        q=self.filter.text().casefold()
        n=0
        for w,item in zip(self.buttons,self.art.motifs.values()):
            shown=(self.group=="全部" or item["group"]==self.group) and q in " ".join([item["id"],item["name"],*item["terms"]]).casefold()
            w.setVisible(shown)
            if shown:
                w.move(round(2+62*(n%6)),2+51*(n//6))
                n+=1
        self.grid.resize(366,51*((n+5)//6))
        self.scroll.verticalScrollBar().setValue(0)

    def draw_badge(self,p,key,r):
        if key=="off":
            glyph(p,"noSymbol",r.adjusted(.075*r.width(),.075*r.height(),-.075*r.width(),-.075*r.height()),ink.secondary)
        else:
            p.save()
            p.translate(r.center())
            p.scale(r.width()/21,r.height()/21)
            self.art.shadow(p,"badge",.8,.5 if ink.dark else .08,.5,key)
            p.restore()
            self.art.paint_mark(p,"badge",key,r)

    def toggle_badge(self):
        if self.popup.isVisible():
            self.close_badge()
            return
        if not self.picker.isEnabled():
            return
        self.popup.show()
        self.popup.raise_()
        from .popover import reveal_popover
        reveal_popover(self.popup,"top")
        QApplication.instance().installEventFilter(self)
        self.picker.update()

    def close_badge(self):
        if self.popup.isHidden():
            return
        QApplication.instance().removeEventFilter(self)
        self.popup.hide()
        self.picker.update()

    def hideEvent(self,event):
        self.close_badge()
        super().hideEvent(event)

    def eventFilter(self,obj,event):
        kind=event.type()
        if kind in (QEvent.Type.MouseButtonPress,QEvent.Type.MouseButtonDblClick):
            point=event.globalPosition().toPoint()
            if not any(w.rect().contains(w.mapFromGlobal(point)) for w in (self.popup,self.picker)):
                self.close_badge()
        elif kind==QEvent.Type.WindowDeactivate and obj is self.owner:
            self.close_badge()
        elif kind==QEvent.Type.KeyPress and event.key()==Qt.Key.Key_Escape:
            self.close_badge()
            return True
        return False

    def set_badge(self,key):
        self.close_badge()
        self.change(badge=key)

    def keyPressEvent(self,e):
        if self.popup.isVisible() and e.key()==Qt.Key.Key_Escape:
            self.toggle_badge()
        else:
            super().keyPressEvent(e)

    def choose(self):
        path,_=QFileDialog.getOpenFileName(self,tr("选取图片"),"","Images (*.png *.jpg *.jpeg *.webp *.tif *.tiff *.bmp *.gif *.avif *.heic)")
        if path:
            self.read_photo(path)

    def paste(self):
        clipboard=QApplication.clipboard()
        img=clipboard.image()
        mime=clipboard.mimeData()
        if img.isNull() and mime and mime.hasUrls():
            for url in mime.urls():
                if url.isLocalFile():
                    self.read_photo(url.toLocalFile())
                    return
        self.set_photo(img)

    def read_photo(self,path):
        reader=QImageReader(path)
        reader.setAutoTransform(True)
        img=reader.read()
        if img.isNull() and path.lower().endswith(".heic"):
            from engine.heif import read_heic
            try:
                img=read_heic(path)
            except (OSError,ValueError):
                pass
        self.set_photo(img)

    def set_photo(self,img):
        if img.isNull():
            self.error.setText(tr("无法读取图片"))
            return
        self.photo=img.scaled(780,780,Qt.AspectRatioMode.KeepAspectRatio,Qt.TransformationMode.SmoothTransformation)
        self.error.clear()
        if not self.tabs.selected:
            self.tabs.buttons[1].click()
        self.change(fillsCover=self.tabs.selected==2)

    def reset(self):
        self.item=projects.folder() | dict(id=self.item["id"])
        self.photo=None
        self.switch.setChecked(True)
        self.tabs.buttons[0].click()
        self.error.clear()
        self.change()

    def save(self):
        self.item["name"]=self.name.text().strip()
        if not self.item["name"]:
            return
        if self.photo is not None:
            name=uuid4().hex
            dest=self.owner.index.photo_path(name)
            try:
                dest.parent.mkdir(exist_ok=True)
                if not self.photo.save(str(dest),"PNG"):
                    raise OSError(tr("无法读取图片"))
            except OSError as exc:
                self.error.setText(str(exc))
                return
            self.item["photograph"]=name
        self.owner.index.save_folder(self.item)
        self.dismiss()
        self.owner.refresh()
