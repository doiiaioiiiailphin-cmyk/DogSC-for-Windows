"""Library shelf, file tiles, projected trace and selection in document coordinates."""
from __future__ import annotations

import math
import time
from PySide6.QtCore import Qt, QRectF, QPointF, QTimer, QEvent
from PySide6.QtGui import QColor, QPainter, QFontMetrics
from PySide6.QtWidgets import QWidget, QScrollBar, QToolTip
from ui_motion import Motion, reduced
from .project_art import text, block, clock, fill_image, CENTER, HAND, divider, selection_wash
from .theme import glyph, tr, ink, font
from .timeline_menu import menu
from .segmented import Segments
from .projects import folder, Record


def relative(stamp):
    age=max(0,time.time()-stamp)
    for seconds,cn,en in ((31536000,"年","year"),(2592000,"个月","month"),(86400,"天","day"),
                          (3600,"小时","hour"),(60,"分钟","minute"),(1,"秒","second")):
        if age>=seconds:
            n=int(age/seconds)
            rest=int(age)%60 if seconds==60 else 0
            if ink.language=="zh":
                return f"{n}{cn}"+(f"{rest}秒" if rest else "")
            value=f"{n} {en}"+("s" if n!=1 else "")
            if rest:
                value+=f", {rest} second"+("s" if rest!=1 else "")
            return value
    return "0秒" if ink.language=="zh" else "0 seconds"


class ProjectView(QWidget):
    def __init__(self,owner):
        super().__init__()
        self.owner=owner
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)
        self.scroll=QScrollBar(Qt.Orientation.Vertical,self)
        self.side=QScrollBar(Qt.Orientation.Vertical,self)
        self.shelf=QScrollBar(Qt.Orientation.Horizontal,self)
        for bar in (self.scroll,self.side,self.shelf):
            bar.valueChanged.connect(self.update)
            bar.setSingleStep(32)
        self.setStyleSheet(f"""
            QScrollBar{{background:transparent;border:none;}}
            QScrollBar:vertical{{width:9px}}QScrollBar:horizontal{{height:9px}}
            QScrollBar::handle{{background:{ink.dim};border-radius:4px;min-height:26px;min-width:26px}}
            QScrollBar::add-line,QScrollBar::sub-line{{width:0;height:0}}""")
        self.toggle=Segments([(True,"网格","cardGrid"),(False,"剪辑轨迹","editTrace")],False,self.mode)
        self.toggle.setParent(self)
        self.toggle.setFixedWidth(72)
        self.hits=[]
        self.boxes={}
        self.cursor_at=QPointF(-1,-1)
        self.press=None
        self.drag=None
        self.target=None
        self.boxing=None
        self.blank=False
        self.shelf_rect=QRectF()
        self.flights={}
        self.springs={}
        self.expanding=Motion(self,"expandTrace",lambda _:self.update(),start=1.)
        self.previous=None
        self.default=folder()
        self.swipe=0.
        self.direction=0
        self.swipe_timer=QTimer(self,singleShot=True,interval=85)
        self.swipe_timer.timeout.connect(self.end_swipe)
        self.autoscroll=QTimer(self,interval=16)
        self.autoscroll.timeout.connect(self.pan)
        self.age_timer=QTimer(self,singleShot=True)
        self.age_timer.timeout.connect(self.update)
        from .assistant_setup import ActivityRing
        self.loading=ActivityRing(20,parent=self)

    def refresh(self,reset=False):
        self.loading.setVisible(not self.owner.loaded)
        if reset:
            self.scroll.setValue(0)
            self.shelf.setValue(0)
            self.previous=None
            self.expanding.stop()
            self.expanding.current=1.
        option=self.toggle.buttons[self.owner.page.grid]
        if not option.isChecked():
            option.setChecked(True)
        self.update()

    def mode(self,grid):
        self.owner.page.grid=grid
        self.refresh()

    def expand(self,item):
        page=self.owner.page
        self.previous=page.expanded if not page.grid else None
        page.expanded=item.id if self.previous!=item.id else None
        page.grid=False
        self.expanding.play(1.,start=0)
        self.refresh()

    def hit(self,rect,op,target=None):
        if rect.intersects(QRectF(self.rect())):
            self.hits.append((rect,op,target))

    def at(self,pt):
        return next(((op,target) for rect,op,target in reversed(self.hits) if rect.contains(pt)),("",None))

    def anchor(self,pt):
        return next((rect for rect,_,_ in reversed(self.hits) if rect.contains(pt)),None)

    def paintEvent(self,event):
        if self.owner.dead:
            return
        self.hits.clear()
        self.boxes.clear()
        self.age_interval=0
        with QPainter(self) as p:
            p.setRenderHints(QPainter.RenderHint.Antialiasing|QPainter.RenderHint.SmoothPixmapTransform)
            p.fillRect(self.rect(),QColor(ink.sheet))
            home=self.owner.page.scope=="home"
            if not home:
                self.rail(p)
            self.side.setVisible(not home and self.side.maximum()>0)
            x=30 if home else 211
            w=self.width()-x-(30 if home else 22)
            y=19-self.scroll.value()
            self.shelf_rect=QRectF()
            if not home or not self.owner.index.folders:
                self.shelf.hide()
            if home and (not self.owner.page.query.strip() or self.owner.index.folders):
                y=self.draw_shelf(p,x,y,w)
            y=self.tools(p,x,y,w,home)
            self.top=y
            end=self.draw_results(p,x,y,w)
            self.scroll.setGeometry(self.width()-10,0,9,self.height())
            self.scroll.setPageStep(self.height())
            self.scroll.setRange(0,max(0,math.ceil(end+self.scroll.value()+19-self.height())))
            self.scroll.setVisible(self.scroll.maximum()>0)
            if self.boxing:
                block(p,self.boxing.translated(0,-self.scroll.value()),selection_wash(.6),4,ink.action)
            if self.drag:
                self.draw_drag(p)
        if not self.age_interval:
            self.age_timer.stop()
        elif not self.age_timer.isActive() or self.age_timer.remainingTime()>self.age_interval:
            self.age_timer.start(self.age_interval)

    def hideEvent(self,event):
        self.age_timer.stop()
        super().hideEvent(event)

    def rail(self,p):
        page=self.owner.page
        p.fillRect(0,0,188,self.height(),QColor(ink.tools))
        p.fillRect(188,0,1,self.height(),QColor(divider()))
        y=9-self.side.value()
        for scope,title,mark in (("home","项目库","libraryHome"),("all","全部项目","projectCards"),
                                 ("recent","最近打开","clock"),("favorites","已收藏","star")):
            r=QRectF(11,y+2,166,33)
            selected=scope==page.scope
            if selected:
                block(p,r,"#20262b" if ink.dark else "#e8eff9",8)
            tone=ink.focus if selected else ink.body
            glyph(p,mark,QRectF(21,y+10,18,18),tone)
            text(p,QRectF(46,y,130,37),tr(title),13,tone)
            self.hit(r,"visit",scope)
            y+=37
        p.fillRect(11,y+10,166,1,QColor(divider(True)))
        text(p,QRectF(21,y+20,120,32),tr("文件夹"),13,ink.secondary)
        glyph(p,"plus",QRectF(150,y+29,17,17),ink.secondary)
        self.hit(QRectF(143,y+21,32,32),"addFolder")
        y+=53
        for item in self.owner.index.folders:
            self.folder_tile(p,QRectF(11,y+2,166,50),item,True)
            y+=54
        self.side.setGeometry(179,0,8,self.height())
        self.side.setPageStep(self.height())
        self.side.setRange(0,max(0,int(y+9+self.side.value()-self.height())))

    def draw_shelf(self,p,x,y,w):
        text(p,QRectF(x,y-4,220,26),tr("文件夹"),17,ink.title,True)
        width=QFontMetrics(font(13)).horizontalAdvance(tr("新建文件夹"))+25
        left=x+w-width
        glyph(p,"folderAdd",QRectF(left,y+2,16,16),ink.secondary)
        text(p,QRectF(left+23,y-2,width,22),tr("新建文件夹"),13,ink.secondary)
        self.hit(QRectF(left,y-2,width,25),"addFolder")
        y+=28
        folders=self.owner.index.folders
        if not folders:
            r=QRectF(x,y,w,118)
            block(p,r,"#1c1c1c" if ink.dark else "#f4f4f4",14)
            self.owner.art.draw(p,QPointF(x+85,y+59),118,self.default)
            text(p,QRectF(x+170,y+35,w-240,22),tr("创建第一个文件夹"),15,ink.title,True)
            text(p,QRectF(x+170,y+60,w-240,23),tr("用贴纸和颜色区分系列，拖入项目即可归类。"),13,ink.secondary)
            glyph(p,"plusCircle",QRectF(x+w-52,y+46,26,26),ink.focus)
            self.hit(r,"addFolder")
            y+=118
        else:
            self.shelf_rect=QRectF(x,y,w,204)
            self.shelf.setGeometry(x,y+195,w,9)
            self.shelf.setPageStep(w)
            self.shelf.setRange(0,max(0,len(folders)*218-16-w))
            self.shelf.setVisible(self.shelf.maximum()>0)
            p.save()
            p.setClipRect(self.shelf_rect)
            for i,item in enumerate(folders):
                r=QRectF(x+218*i-self.shelf.value(),y+11,202,182)
                if r.intersects(self.shelf_rect):
                    self.folder_tile(p,r,item,False)
            p.restore()
            y+=204
        p.fillRect(QRectF(x,y+16,w,1),QColor(divider()))
        return y+33

    def folder_tile(self,p,r,item,small):
        if not r.intersects(QRectF(self.rect())):
            return
        id=item["id"]
        over=r.contains(self.cursor_at) and (small or self.shelf_rect.contains(self.cursor_at))
        receiving=id==self.target
        selected=id==self.owner.folder_id
        if selected or receiving:
            block(p,r,selection_wash(),9 if small else 12,ink.focus if receiving else None,1.5)
        target=float(over or receiving)
        if id not in self.flights:
            self.flights[id]=Motion(self,"folderRaise",lambda _:self.update())
            self.springs[id]=Motion(self,"snappy",lambda _:self.update())
        flight=self.flights[id]
        spring=self.springs[id]
        if flight.end!=target:
            flight.play(target)
        if spring.end!=float(receiving):
            spring.play(float(receiving))
        x,y=r.x(),r.y()
        width=(39 if small else 152)*(1+.055*spring.current if not reduced() else 1)
        self.owner.art.draw(p,QPointF(x+28.5,y+25) if small else QPointF(x+101,y+65),
                            width,item,flight.current if not reduced() else 0.,self.owner.sample(id,small))
        count=len(self.owner.members.get(id,[]))
        if small:
            text(p,QRectF(x+57,y,80,50),item["name"],13,ink.focus if selected else ink.body)
            text(p,QRectF(x+137,y,20,50),str(count),11,ink.secondary,align=Qt.AlignmentFlag.AlignRight)
        else:
            text(p,QRectF(x,y+131,202,20),item["name"],14,ink.title,True,CENTER)
            text(p,QRectF(x,y+154,202,19),tr("%ld 个项目").replace("%ld",str(count)),12,ink.secondary,align=CENTER)
        visible=r if small else r.intersected(self.shelf_rect)
        self.hit(visible,"folder",item)
        if over and not small and not self.drag:
            edit=QRectF(x+178,y,24,24)
            block(p,edit,ink.textField,12)
            glyph(p,"pencil",edit.adjusted(4,4,-4,-4),ink.body)
            self.hit(edit.intersected(visible),"edit",item)

    def tools(self,p,x,y,w,home):
        title=self.owner.heading
        end=x+w
        if home:
            size=QFontMetrics(font(13)).horizontalAdvance(tr("查看全部"))+23
            end-=size
            glyph(p,"chevron",QRectF(end,y+7,16,16),ink.focus)
            text(p,QRectF(end+23,y-1,size,30),tr("查看全部"),13,ink.focus)
            self.hit(QRectF(end,y,size,30),"visit","all")
            end-=16
        self.toggle.move(end-72,y)
        self.toggle.setVisible(-30<y<self.height())
        end-=88
        if not home and self.owner.page.scope!="recent":
            sort=tr(self.owner.page.sort)
            size=QFontMetrics(font(13)).horizontalAdvance(sort)+20
            end-=size
            glyph(p,"chevronDown",QRectF(end,y+8,13,13),'#dcdcdc' if ink.dark else '#262626')
            text(p,QRectF(end+18,y-1,size,30),sort,13,'#dcdcdc' if ink.dark else '#262626')
            self.hit(QRectF(end,y,size,30),"sort")
        width=min(QFontMetrics(font(17,True)).horizontalAdvance(title)+5,end-x-145)
        text(p,QRectF(x,y-1,width,30),title,17,ink.title,True)
        if len(self.owner.selected)>1:
            count=tr("已选 %lld 项").replace("%lld",str(len(self.owner.selected)))
            text(p,QRectF(x+width+10,y-1,136,30),count,12,ink.focus,medium=True)
        return y+46

    def draw_results(self,p,x,y,w):
        lib=self.owner
        page=lib.page
        if not lib.loaded:
            self.loading.move(round(x+w/2-10),round(y))
            return y
        if not lib.results:
            searching=bool(page.query.strip())
            mark="search" if searching else "star" if page.scope=="favorites" else "projectFolder" if lib.folder_id else "projectCards"
            glyph(p,mark,QRectF(x+w/2-18,y+50,36,36),ink.secondary)
            caption="没有匹配的项目" if searching else "暂无收藏" if page.scope=="favorites" else "暂无项目"
            text(p,QRectF(x,y+96,w,23),tr(caption),13,ink.secondary,align=CENTER)
            if not searching and page.scope!="favorites":
                for i,title in enumerate(["新建项目"]+(["从全部项目添加"] if lib.folder_id else [])):
                    rect=QRectF(x+w/2-130,y+125+i*29,260,23)
                    text(p,rect,tr(title),13,ink.focus if not i else ink.secondary,align=CENTER)
                    self.hit(rect,"new" if not i else "visit","all")
            return y+227
        cols=max(1,(w+19)//217) if page.grid else 1
        width=(w+19)/cols-19
        for i,item in enumerate(lib.results):
            expanded=not page.grid and page.expanded==item.id
            progress=self.expanding.current
            amount=progress if expanded else 1-progress if self.previous==item.id else 0
            height=width*9/16+70 if page.grid else 74+133*amount
            r=QRectF(x+(i%cols)*(width+19),y,width,height)
            self.boxes[item.id]=r.translated(0,self.scroll.value())
            if r.intersects(QRectF(self.rect())):
                self.tile(p,r,item,expanded,amount)
            if i%cols==cols-1 or i==len(lib.results)-1:
                y+=height+(24 if page.grid else 0)
        return y

    def tile(self,p,r,item,expanded,amount):
        lib=self.owner
        grid=lib.page.grid
        trace=lib.trace(item,expanded)
        detail=lib.index.details(item.source)
        pos=trace.position if trace else 0
        over=r.contains(self.cursor_at)
        selected=item.id in lib.selected
        if (expanded or over) and not grid:
            block(p,r,'#1e1e1e' if ink.dark else '#f2f2f2',13)
        self.hit(r,"item",item)
        x,y,w,h=r.getRect()
        if grid:
            cover=QRectF(x,y,w,w*9/16)
            title=QRectF(x,cover.bottom()+5,w-34,20)
            more=QRectF(x+w-23,title.y()-4,23,28)
            track=QRectF(x,r.bottom()-18,w,17)
        else:
            cover=QRectF(x+8+amount*8,y+14,82+22*amount,46+13*amount)
            more=QRectF(r.right()-31-38*amount,cover.center().y()-14,23,28)
            # Only the collapsed row uses the fixed 109×31 hover target.
            # The expanded action shares LibraryLabel.libraryPrimary().
            if expanded:
                caption=tr("继续剪辑")
                width=14*2+16+7+QFontMetrics(font(13,True)).horizontalAdvance(caption)
                resume=QRectF(more.left()-14-width,cover.center().y()-16.5,width,33)
            else:
                resume=QRectF(more.left()-123,cover.center().y()-15.5,109,31)
            left=cover.right()+14
            title=QRectF(left,cover.center().y()-21,resume.left()-left-12 if expanded else 169,21)
            if expanded:
                block(p,resume,ink.action,9)
                glyph(p,"arrowRight",QRectF(resume.left()+14,resume.center().y()-8,16,16),ink.inverse)
                text(p,resume.adjusted(14+16+7,0,-14,0),caption,13,ink.inverse,True,CENTER)
                arrow=more.translated(32,0)
                glyph(p,"chevronUp",arrow.adjusted(6,6,-6,-6),ink.title)
                self.hit(arrow,"expand",item)
            else:
                if over:
                    block(p,resume,selection_wash(),8)
                caption=tr("从 %@ 继续").replace("%@",clock(pos)) if pos>0 else tr("导入素材" if item.empty else "继续剪辑")
                text(p,resume.translated(0,-1),caption,12,ink.focus,align=CENTER,medium=True)
            self.hit(resume,"open",item)
            track=QRectF(x+16,y+85,w-32,108) if expanded else QRectF(left+183,y+20,max(0,resume.x()-left-197),33)
            if not selected and not expanded:
                p.fillRect(QRectF(x+103,r.bottom()-1,w-103,1),QColor(divider()))
        if trace and trace.cover is not None:
            fill_image(p,trace.cover,cover,8)
        else:
            block(p,cover,'#212121' if ink.dark else '#efefef',8)
            size=26 if grid else 18
            glyph(p,"importCard" if item.empty else "opening",
                  QRectF(cover.center().x()-size/2,cover.center().y()-size/2,size,size),ink.secondary)
        if trace and trace.duration:
            stamp=clock(trace.duration)
            side=QFontMetrics(font(10,True,True)).horizontalAdvance(stamp)+10
            tag=QRectF(cover.right()-side-4,cover.bottom()-21,side,17)
            block(p,tag,"#A6000000",4)
            text(p,tag,stamp,10,"white",True,CENTER,True)
            if track.width()>10:
                p.save()
                p.setClipRect(r.adjusted(-4,0,4,0))
                if expanded:
                    p.setOpacity(min(1,max(0,amount)))
                trace.draw(p,track,expanded,grid)
                p.restore()
                self.hit(track.intersected(r),"expand",item)
        favorite=detail.get("favorite")
        title_size=16 if expanded else 13.5
        name_rect=title.adjusted(0,0,-22 if favorite or over else 0,0)
        text(p,name_rect,item.title,title_size,ink.title,True)
        if favorite or over:
            dx=min(name_rect.width(),QFontMetrics(font(math.ceil(title_size),True)).horizontalAdvance(item.title))
            star=QRectF(title.left()+dx+6,title.center().y()-8,16,16)
            glyph(p,"starFilled" if favorite else "star",star,ink.focus)
            self.hit(star.adjusted(-3,-3,3,3),"star",item)
        error=trace and trace.error
        caption=tr("无法读取项目") if error else tr("空项目") if item.empty else relative(item.modified)
        if not error and not item.empty:
            interval=1000 if time.time()-item.modified<3600 else 60000
            self.age_interval=min(self.age_interval or interval,interval)
        details=QRectF(title.x(),title.bottom()+1,w-71 if grid and pos>0 else w if grid else title.width(),19)
        text(p,details,caption,11.5,ink.signal if error else ink.secondary)
        if error:
            self.hit(details,"error",item)
        details.setLeft(details.x()+QFontMetrics(font(12)).horizontalAdvance(caption)+6)
        folder_name=next((f["name"] for f in lib.index.folders if f["id"]==detail.get("folder")),"")
        if folder_name and not error:
            glyph(p,"folder",QRectF(details.left(),details.top()+3,13,13),ink.secondary)
            details.setLeft(details.left()+19)
        if not error:
            fps=f"·  {trace.fps} fps" if trace and expanded else ""
            if fps:
                span=QFontMetrics(font(12)).horizontalAdvance(fps)+4
                room=max(0,details.width()-span-6)
                pos_x=details.x()+min(room,QFontMetrics(font(12)).horizontalAdvance(folder_name)+6 if folder_name else 0)
                text(p,QRectF(pos_x,details.top(),span,19),fps,11.5,ink.secondary)
                details.setWidth(room)
            if details.width()>0:
                text(p,details,folder_name,11.5,ink.secondary)
        if grid and pos>0:
            text(p,QRectF(x+w-67,details.y(),67,19),clock(pos),11,ink.secondary,align=Qt.AlignmentFlag.AlignRight)
        glyph(p,"ellipsis",more.adjusted(3,5.5,-3,-5.5),'#dcdcdc' if ink.dark else '#262626')
        self.hit(more,"menu",item)
        if selected:
            border=r.adjusted(-5,-5,5,5) if grid else r.adjusted(0,2,0,-2)
            block(p,border.adjusted(.75,.75,-.75,-.75),selection_wash(.55),11.25 if grid else 10.25,ink.focus,1.5)

    def draw_drag(self,p):
        item,ids,_=self.drag
        x,y=self.cursor_at.toTuple()
        x+=14 if x+211<self.width() else -211
        y+=13 if y+55<self.height() else -55
        block(p,QRectF(x-2,y,201,46),"#16000000",12)
        block(p,QRectF(x,y,197,42),ink.raised,11)
        cover=QRectF(x+6,y+6,52,30)
        trace=self.owner.trace(item)
        if trace and trace.cover:
            fill_image(p,trace.cover,cover,6)
        else:
            block(p,cover,'#212121' if ink.dark else '#efefef',6)
            glyph(p,"projectCards",QRectF(x+22,y+11,19,19),ink.title)
        text(p,QRectF(x+66,y,93 if len(ids)>1 else 121,42),item.title,12,ink.title)
        if len(ids)>1:
            badge=QRectF(x+162,y+11,26,20)
            block(p,badge,ink.action,10)
            text(p,badge,str(len(ids)),11,ink.inverse,True,CENTER)

    def mousePressEvent(self,e):
        if e.button() in (Qt.MouseButton.BackButton,Qt.MouseButton.ForwardButton):
            self.owner.travel(-1 if e.button()==Qt.MouseButton.BackButton else 1)
            return
        self.setFocus()
        QToolTip.hideText()
        self.cancel()
        self.cursor_at=e.position()
        op,t=self.at(e.position())
        if e.button()==Qt.MouseButton.RightButton:
            if isinstance(t,(dict,Record)):
                self.owner.actions(t,e.globalPosition().toPoint())
            return
        if e.button()!=Qt.MouseButton.LeftButton:
            return
        self.press=(e.position(),op,t,e.modifiers(),self.scroll.value())
        if not op and e.position().y()>=self.top-14 and (self.owner.page.scope=="home" or e.position().x()>188):
            self.base=set(self.owner.selected)
            self.blank=True
        self.update()

    def mouseDoubleClickEvent(self,e):
        op,t=self.at(e.position())
        if e.button()==Qt.MouseButton.LeftButton and op=="item" and not e.modifiers():
            self.cancel()
            self.owner.open_project(t.source)
        else:
            self.mousePressEvent(e)

    def _move_selection(self):
        point,op,t,mods,scroll=self.press
        if self.blank:
            start=point+QPointF(0,scroll)
            end=self.cursor_at+QPointF(0,self.scroll.value())
            dx,dy=(end-start).toTuple()
            if self.boxing is None and math.hypot(dx,dy)<4:
                if self.direction or self.swipe:
                    self.end_swipe(cancelled=True)
                return
            box=QRectF(start,end).normalized()
            box.setWidth(max(1.,box.width()))
            box.setHeight(max(1.,box.height()))
            values={key for key,r in self.boxes.items() if box.intersects(r)}
            add=mods & (Qt.KeyboardModifier.ControlModifier|Qt.KeyboardModifier.ShiftModifier)
            if self.boxing is None and not values and not add and abs(dy)<=8 and (self.owner.past if dx>0 else self.owner.future):
                self.swipe_update(dx,dy)
                return
            self.end_swipe(cancelled=True)
            self.boxing=box
            if add:
                values.update(self.base)
            self.owner.selected=values
        elif isinstance(t,Record) and (self.drag or math.hypot(*(self.cursor_at-point).toTuple())>=4):
            if not self.drag:
                if t.id not in self.owner.selected:
                    self.owner.select(t,Qt.KeyboardModifier.NoModifier)
                self.drag=(t,set(self.owner.selected),self.owner.index.revision)
                self.owner.update_history()
            op,target=self.at(self.cursor_at)
            self.target=target["id"] if op in ("folder","edit") else None
        if self.drag or self.boxing is not None:
            if not self.autoscroll.isActive():
                self.autoscroll.start()

    def pan(self):
        if not self.press:
            self.autoscroll.stop()
            return
        y=self.cursor_at.y()
        if self.drag and self.shelf_rect.contains(self.cursor_at):
            x=self.cursor_at.x()
            dx=-12 if x<self.shelf_rect.left()+24 else 12 if x>self.shelf_rect.right()-24 else 0
            if dx:
                self.shelf.setValue(self.shelf.value()+dx)
        if self.drag and self.owner.page.scope!="home" and self.cursor_at.x()<188:
            self.side.setValue(self.side.value()+(-18 if y<20 else 18 if y>self.height()-20 else 0))
        dy=min(18,max(0,y-self.height()+18))+max(-18,min(0,y-18))
        if dy:
            if self.drag and self.owner.page.scope=="home" and self.owner.index.folders and y<20:
                self.scroll.setValue(0)
            elif self.boxing is not None:
                self.scroll.setValue(self.scroll.value()+round(dy))
        if dy or self.drag:
            self._move_selection()
            self.update()

    def mouseMoveEvent(self,e):
        self.cursor_at=e.position()
        if self.press:
            self._move_selection()
        self.sync_hover(self.cursor_at)
        self.update()

    def sync_hover(self,pt):
        op,target=self.at(pt)
        self.setCursor(HAND if op else Qt.CursorShape.ArrowCursor)
        tip="编辑文件夹" if op=="edit" else ""
        self.setAccessibleDescription(tr("更多") if op=="menu" else "")
        if op=="addFolder" and self.owner.page.scope!="home":
            tip="新建文件夹"
        if op=="expand":
            tip="收起轨迹" if not self.owner.page.grid and self.owner.page.expanded==target.id else "展开剪辑轨迹"
        if op=="star":
            tip="取消收藏" if self.owner.index.details(target.source).get("favorite") else "收藏"
        if op=="error":
            tip=getattr(self.owner.trace(target),"error","")
        tip="" if self.press else tr(tip)
        if self.toolTip()!=tip:
            if self.toolTip() and QToolTip.text()==self.toolTip():
                QToolTip.hideText()
            self.setToolTip(tip)

    def event(self,event):
        if event.type()==QEvent.Type.ToolTip:
            self.sync_hover(event.pos())
        return super().event(event)

    def leaveEvent(self,e):
        if not self.press:
            self.cursor_at=QPointF(-1,-1)
            self.setToolTip("")
            self.update()

    def cancel(self):
        active=self.press is not None
        if self.boxing is not None:
            self.owner.selected=self.base
        dragged=self.drag is not None
        self.press=self.drag=self.target=self.boxing=None
        self.blank=False
        if dragged:
            self.owner.update_history()
        if self.direction or self.swipe:
            self.end_swipe(cancelled=True)
        self.autoscroll.stop()
        self.update()
        return active

    def mouseReleaseEvent(self,e):
        if not self.press or e.button()!=Qt.MouseButton.LeftButton:
            return
        point,op,target,mods,_=self.press
        self.cursor_at=e.position()
        if self.drag:
            _,ids,revision=self.drag
            hit,f=self.at(self.cursor_at)
            self.cancel()
            if hit in ("folder","edit") and revision==self.owner.index.revision:
                self.owner.move_projects(ids,f["id"])
            return
        if self.blank:
            self._move_selection()
            if self.boxing is not None:
                self.owner.anchor=next((r.id for r in self.owner.results if r.id in self.owner.selected),None)
            elif self.direction:
                self.press=None
                self.end_swipe()
            elif not mods & (Qt.KeyboardModifier.ControlModifier|Qt.KeyboardModifier.ShiftModifier):
                self.owner.selected.clear()
                self.owner.anchor=None
            self.boxing=None
        self.cancel()
        if (point-e.position()).manhattanLength()>6:
            return
        owner=self.owner
        if op=="item":
            owner.select(target,mods)
        elif op=="folder":
            owner.visit(target["id"])
        elif op=="visit":
            owner.visit(target)
        elif op=="addFolder":
            owner.edit_folder()
        elif op=="edit":
            owner.edit_folder(target)
        elif op=="star":
            owner.favorite(target)
            self.sync_hover(self.cursor_at)
        elif op=="new":
            owner.new_project()
        elif op=="open":
            owner.open_project(target.source)
        elif op=="expand":
            self.expand(target)
        elif op=="menu":
            owner.actions(target,anchor=self.anchor(e.position()))
        elif op=="sort":
            from .project_library import SORTS
            def choose(by):
                owner.page.sort=by
                owner.refresh()
            options=[(name,lambda name=name:choose(name),"check" if name==owner.page.sort else None)
                     for name in SORTS]
            menu(self,[("排序",options)],anchor=self.anchor(e.position()))

    def wheelEvent(self,e):
        delta=e.pixelDelta()
        dp=delta if not delta.isNull() else e.angleDelta()
        dx,dy=dp.x(),dp.y()
        over=self.shelf_rect.contains(e.position()) and self.shelf.maximum()>0
        if over and (abs(dx)>abs(dy) or e.modifiers() & Qt.KeyboardModifier.ShiftModifier):
            self.shelf.setValue(self.shelf.value()-int(dx or dy))
        elif abs(dx)>abs(dy)*1.5 and not self.press:
            self.swipe_update(self.swipe+dx,dy)
            self.swipe_timer.start()
        elif dy:
            bar=self.side if e.position().x()<188 and self.owner.page.scope!="home" else self.scroll
            bar.setValue(bar.value()-int(dy if not delta.isNull() else dy*.6))
        if e.phase()==Qt.ScrollPhase.ScrollEnd and self.swipe:
            self.end_swipe()
        e.accept()

    def swipe_update(self,x,y):
        now=time.monotonic()
        if not self.direction:
            if abs(x)+abs(y)<9 or abs(x)<=abs(y)*1.5 or not (self.owner.past if x>0 else self.owner.future):
                self.swipe=x
                return
            self.direction=1 if x>0 else -1
            self.swipe_speed=0
        elif x==self.swipe:
            return
        else:
            self.swipe_speed=(max(0,self.direction*x)-max(0,self.direction*self.swipe))/max(.005,now-self.swipe_time)
        self.swipe=x
        self.swipe_time=now
        self.owner.arrows[0 if self.direction>0 else 1].feedback(max(0,self.direction*x)/(360*.91*.48))

    def end_swipe(self,cancelled=False):
        self.swipe_timer.stop()
        direction=self.direction
        distance=self.swipe*direction
        self.direction=0
        self.swipe=0.
        if not direction:
            return
        for arrow in self.owner.arrows:
            arrow.feedback(0.)
        speed=self.swipe_speed if time.monotonic()-self.swipe_time<.105 else 0
        if not cancelled and speed>-460 and (distance>=360*.91*.48 or distance>=32 and speed>550):
            self.owner.travel(-direction)
