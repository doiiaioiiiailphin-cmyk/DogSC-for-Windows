"""Interaction host for EditorOpeningTiming.swift and the non-gallery presets."""
from __future__ import annotations

from PySide6.QtWidgets import QWidget,QAbstractButton,QLabel,QSizePolicy,QDoubleSpinBox
from PySide6.QtCore import Qt,QRectF,QTimer,QSignalBlocker
from PySide6.QtGui import QColor,QFont

from engine.native_opening import stage
from engine.drawing import painting,shaped
from ui_motion import Motion
from .theme import tr,ink,glyph,tool,label,row,col,icon,button
from .segmented import Segments
from .opening_inspector import _commit,roster,CENTER,_preview

ELEMENTS=("屏幕","摄像头","贴图")
SYMBOLS=("rectangle.on.rectangle","video.fill","photo.on.rectangle.angled")
CURVES=tuple((k,label,"openingTiming."+k) for k,label in (("smooth","顺滑"),("swift","利落"),("gentle","柔和")))
_DURATION="调整开场总时长"
_GAP="调整开场元素间隔"


def _seconds(t):
    return f"{t:.2f}".rstrip("0").rstrip(".")


class Interval(QAbstractButton):
    def __init__(self,rail,i):
        super().__init__(rail)
        self.rail=rail
        self.index=i
        self.drag=None
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setToolTip(tr("拖动调间隔 · 右端调时长" if i else "拖动调时长"))
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.OpenHandCursor if i else Qt.CursorShape.SizeHorCursor)
        self.hover=Motion(self,"hover",lambda *_:self.update())
        self.setFixedHeight(24)

    def enterEvent(self,event):
        self.hover.play(1.)
        super().enterEvent(event)

    def leaveEvent(self,event):
        self.hover.play(0.)
        super().leaveEvent(event)

    def keyPressEvent(self,event):
        if event.key() in (Qt.Key.Key_Left,Qt.Key.Key_Right) and self.drag is None:
            large=bool(event.modifiers()&Qt.KeyboardModifier.ShiftModifier)
            delta=((.2 if large else .05) if self.index else (.5 if large else .1))
            self.rail.adjust(self.index>0,delta*(1 if event.key()==Qt.Key.Key_Right else -1))
            event.accept()
        else:super().keyPressEvent(event)

    def _stagger(self,event):
        return self.index>0 and event.position().x()<self.width()-16

    def mousePressEvent(self,event):
        if event.button()!=Qt.MouseButton.LeftButton:return
        self.drag=[event.globalPosition().x(),self._stagger(event),0.,self.rail.domain,self.rail.rail_width()]
        self.update()
        event.accept()

    def _change(self,event):
        if self.drag is None:return
        x,gap,previous,domain,width=self.drag
        change=event.globalPosition().x()-x
        if change==previous:return
        doc=self.rail.owner.doc
        if self.rail.active is None:
            if abs(change)<1 or doc._gesture:return
            doc.begin("调整开场时序")
            self.rail.active=doc._gesture
            self.rail.frozen=domain
        if doc._gesture is not self.rail.active:
            self._end()
            return
        packet=stage(self.rail.owner.values,0.,*self.rail.elements,domain,width,
                     self.index if gap else -1,previous,change)
        self.drag[2]=change
        self.rail.adjust(gap,packet[45])

    def mouseMoveEvent(self,event):
        if self.drag is None:
            self.setCursor(Qt.CursorShape.OpenHandCursor if self._stagger(event) else Qt.CursorShape.SizeHorCursor)
        else:self._change(event)

    def mouseReleaseEvent(self,event):
        if self.drag is not None and event.button()==Qt.MouseButton.LeftButton:
            self._change(event)
            self._end()

    def hideEvent(self,event):
        if self.drag is not None:self._end()
        super().hideEvent(event)

    def _end(self):
        self.drag=None
        if self.rail.active is not None:
            doc=self.rail.owner.doc
            gesture=self.rail.active
            self.rail.active=None
            self.rail.frozen=1.
            if doc._gesture is gesture:doc.commit()
            if self.rail.owner.stage:self.rail.owner.stage.restart()
            self.rail.refresh()
        self.update()

    def paintEvent(self,event):
        active=self.drag is not None
        with painting(self) as p:
            accent=QColor(ink.action)
            if not active:accent.setAlphaF(.10+.09*max(0.,min(1.,self.hover.current)))
            p.fillPath(shaped(QRectF(self.rect()),12),accent)
            text=QColor("white" if active else ink.focus)
            if self.width()>84:
                f=p.font()
                f.setPixelSize(11)
                f.setWeight(QFont.Weight.DemiBold)
                p.setFont(f)
                scale=max(.7,min(1.,(self.width()-30)/max(1,p.fontMetrics().horizontalAdvance(self.text()))))
                p.save()
                p.translate(10,12)
                p.scale(scale,scale)
                p.setPen(text)
                p.drawText(QRectF(0,-12,self.width()/scale,24),Qt.AlignmentFlag.AlignVCenter,self.text())
                p.restore()
            if self.width()>=18:
                text.setAlphaF(.65)
                p.fillPath(shaped(QRectF(self.width()-9.5,7,2.5,10),1.25),text)


class Schedule(QWidget):
    def __init__(self,owner):
        super().__init__()
        self.owner=owner
        self.frozen=1.
        self.active=None
        self.elements=roster(owner)
        data=stage(owner.values,0.,*self.elements)
        self.domain=data[27]
        self.count=int(data[28])
        self.bars=[Interval(self,i) for i in range(self.count)]
        self.setFixedHeight(20+self.count*40)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Fixed)
        self.refresh()

    def rail_width(self):return max(self.width()-78,40)-6

    def resizeEvent(self,event):
        super().resizeEvent(event)
        self.refresh()

    def refresh(self):
        self.data=stage(self.owner.values,0.,*self.elements,self.frozen,self.rail_width())
        self.domain=self.data[27]
        for i,b in enumerate(self.bars):
            element,lo,hi,x,w=self.data[30+i*5:35+i*5]
            b.setAccessibleName(tr(ELEMENTS[int(element)]))
            value=f"{_seconds(lo)}–{_seconds(hi)}s"
            b.setAccessibleDescription(value)
            b.setText(value)
            b.setGeometry(81+round(x),25+i*40,max(1,round(w)),24)
        self.update()

    def adjust(self,gap,delta):
        k="opening_stagger" if gap else "opening_duration"
        value=self.owner.values[k]+delta
        _commit(self.owner,_GAP if gap else _DURATION,
                **{k:max(0,min(self.data[29],value)) if gap else max(.4,min(8.,value))})

    def paintEvent(self,event):
        with painting(self) as p:
            f=p.font()
            f.setPixelSize(10)
            f.setWeight(QFont.Weight.Medium)
            p.setFont(f)
            p.setPen(QColor(ink.secondary))
            for second in range(0,int(self.domain+.001)+1,2 if self.domain>4 else 1):
                x=81+self.rail_width()*second/self.domain
                p.drawText(QRectF(x-16,0,32,14),CENTER,f"{second}s")
            f.setPixelSize(12)
            f.setWeight(QFont.Weight.Normal)
            p.setFont(f)
            for i,b in enumerate(self.bars):
                y=37+40*i
                sym=SYMBOLS[int(self.data[30+i*5])]
                glyph(p,sym,QRectF(0,y-7,14,14),ink.secondary)
                p.setPen(QColor(ink.secondary))
                p.drawText(QRectF(20,y-9,50,18),Qt.AlignmentFlag.AlignVCenter,b.accessibleName())
                p.fillPath(shaped(QRectF(78,y-15,self.width()-78,30),15),QColor(ink.control))

def _heading(text):
    item=label(text)
    item.setStyleSheet("font-size:12px;font-weight:500;")
    item.setFixedHeight(15)
    return item


def disclosure(owner,key,title,mark=""):
    ident="opening_"+key
    expanded=ident in owner.expanded_sections
    def toggle():
        owner.expanded_sections.symmetric_difference_update({ident})
        owner.refresh(True)
    row_button=button("",toggle)
    row_button.setFixedHeight(44)
    row_button.setStyleSheet("QPushButton{background:transparent;padding:0;border:none;border-radius:9px;}"
                             "QPushButton:hover{background:rgba(128,128,128,19);}")
    row_button.setAccessibleName(tr(title))
    row_button.setAccessibleDescription(tr("已展开" if expanded else "已折叠"))
    owner.inputs[ident]=row_button
    layout=row(row_button,(10,0,10,0),10)
    if mark:
        symbol=QLabel()
        symbol.setPixmap(icon(mark,16,ink.secondary).pixmap(16,16))
        layout.addWidget(symbol)
    name=label(title)
    name.setStyleSheet("font-size:14px;font-weight:500;")
    layout.addWidget(name,1)
    tip=QLabel()
    tip.setAlignment(CENTER)
    tip.setFixedWidth(20)
    tip.setPixmap(icon("chevronDown" if expanded else "chevron",12,ink.secondary).pixmap(12,12))
    layout.addWidget(tip)
    for item in row_button.findChildren(QLabel):
        item.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    owner.form.addWidget(row_button)
    return expanded


def _order(owner,values):
    from .inspector import Switch
    options=values["opening_order"]
    def move(i,delta):
        order=list(options)
        n=i+delta
        if n not in range(len(order)):return
        order.insert(n,order.pop(i))
        _commit(owner,"调整开场顺序",True,opening_order=tuple(order))
    def toggle(key,on):
        seq=[e for e in values["opening_elements"] if e!=key]
        if on:seq.append(key)
        _commit(owner,"加入开场元素" if on else "移出开场元素",True,opening_elements=tuple(seq))
    rows=col(margin=(10,14,10,8),gap=7)
    for i,element in enumerate(options):
        index=ELEMENTS.index(element)
        box=row(gap=7)
        rank=label(str(i+1))
        rank.setAlignment(CENTER)
        rank.setFixedSize(18,18)
        rank.setStyleSheet(f"font-size:10px;font-weight:bold;background:{ink.control};color:{ink.dim};border-radius:9px;")
        box.addWidget(rank)
        name=row(gap=6)
        symbol=QLabel()
        symbol.setFixedSize(16,26)
        symbol.setAlignment(CENTER)
        symbol.setPixmap(icon(SYMBOLS[index],14,ink.secondary).pixmap(14,14))
        name.addWidget(symbol)
        title=label(element)
        title.setStyleSheet("font-size:11px;font-weight:500;")
        name.addWidget(title,1)
        box.addLayout(name,1)
        for sign,direction,tip in ((-1,"chevron.up","提前进入"),(1,"chevron.down","延后进入")):
            action=tool(direction,tip,lambda a=i,d=sign:move(a,d),22,14)
            action.setEnabled(i+sign in range(len(options)))
            box.addWidget(action)
            owner.inputs[f"opening_{index}_"+("up" if sign<0 else "down")]=action
        control=Switch(element in values["opening_elements"],getattr(owner,"switch_plays",None),("opening",element))
        control.setAccessibleName(tr(element))
        control.toggled.connect(lambda on,k=element:toggle(k,on))
        owner.inputs[f"opening_{index}_include"]=control
        box.addWidget(control)
        rows.addLayout(box)
    owner.form.addLayout(rows)


def build(owner,outer):
    values=owner.values
    form=owner.form
    form.addWidget(_heading("节奏"))
    form.addSpacing(7)
    def select(curve):
        _commit(owner,"调整开场节奏",opening_curve=curve)
    choices=Segments(CURVES,values["opening_curve"],select,owner)
    owner.group_buttons.append(choices.group)
    owner.inputs["opening_curve"]=choices
    form.addWidget(choices)
    form.addSpacing(14)
    header=row(gap=4)
    header.addWidget(_heading("时序"),1)
    preview=_preview(owner)
    preview.setText(tr("预览开场"))
    preview.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
    preview.setFixedWidth(max(66,preview.fontMetrics().horizontalAdvance(preview.text())+22))
    preview.setStyleSheet(f"QToolButton{{font-size:11px;font-weight:500;color:{ink.focus};padding:0;border:none;}}")
    header.addWidget(preview)
    form.addLayout(header)
    form.addSpacing(7)
    schedule=Schedule(owner)
    owner.inputs["opening_timeline"]=schedule
    form.addWidget(schedule)
    form.addSpacing(14)
    owner.form=outer
    if disclosure(owner,"values","数值"):
        owner.form=col(margin=(10,4,10,8),gap=6)
        outer.addLayout(owner.form)
        def numeric(key,name,low,high):
            owner.slider(name,key,low,high,suffix="s",decimals=2,fn=lambda n:
                         _commit(owner,_DURATION if low else _GAP,merge=key,**{key:n}))
            bar=owner.inputs[key]
            bar.sliderReleased.connect(lambda:owner.stage.restart() if owner.stage else None)
            layout=owner.form.itemAt(owner.form.count()-1).layout()
            edit=layout.itemAt(layout.count()-1).widget()
            edit.setFixedWidth(45 if key=="opening_duration" else 52)
            layout.itemAt(layout.count()-2).spacerItem().changeSize(7 if key=="opening_duration" else 0,0)
            owner.inputs[key+"_edit"]=edit
        numeric("opening_duration","总时长",.4,8)
        if schedule.count>1:numeric("opening_stagger","元素间隔",0.,schedule.data[29])
        elif schedule.count==0:owner.form.addWidget(label("无参与元素","small"))
        owner.form=outer
    outer.addSpacing(14)
    if disclosure(owner,"order","元素与顺序","list.number"):_order(owner,values)
    owner.form=col(margin=(10,0,10,0),gap=0)
    outer.addLayout(owner.form)


def sync(owner):
    sheet=owner.inputs.get("opening_timeline")
    if not sheet:return
    sheet.refresh()
    for key in ("opening_duration","opening_stagger"):
        bar=owner.inputs.get(key)
        edit=owner.inputs.get(key+"_edit")
        if not bar or not edit:continue
        value=owner.values[key]
        with QSignalBlocker(bar),QSignalBlocker(edit):
            if key=="opening_stagger":
                bar.setMaximum(round(sheet.data[29]*100))
                edit.setMaximum(sheet.data[29])
            edit.setValue(value)
            bar.setValue(round(value*100))
