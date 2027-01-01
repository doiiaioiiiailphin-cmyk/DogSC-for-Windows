"""DogSC cursor controls and the upstream demo trajectory."""
from __future__ import annotations
import json
import math
from functools import lru_cache

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, QElapsedTimer, QSize
from PySide6.QtGui import QColor,QPainter,QPen,QLinearGradient,QConicalGradient,QFontMetrics
from PySide6.QtWidgets import QLabel,QWidget,QAbstractButton,QSizePolicy,QPushButton

from engine.cursor_art import feedback,resolve,tint
from engine.drawing import shaped
from engine.native_core import NativePointer,CLICK_IDS
from engine.sync import placement
from .theme import button,tool,ink,tr,row,col,line,label,font,icon
from .inspector_cards import ChoiceGrid, inspector_asset, plate, native, segments

CENTER=Qt.AlignmentFlag.AlignCenter
DARK="dogsc.rounded-arrow"
WHITE="dogsc.rounded-arrow.white"
COLORS=(("紫色","#7C5CFC"),("蓝色","#38BDF8"),("绿色","#10B981"),
        ("橙色","#F97316"),("粉色","#EC4899"),("白色","#FFFFFF"))
CLICK_LABELS=("涟漪","光晕","双环","微闪","无")
CLICK_NAMES=("涟漪扩散","柔和光晕","弹性双环","聚焦微闪","无")


@lru_cache(maxsize=1)
def assets():
    return {("system" if not a["index"] else a["id"]):a for a in json.loads(inspector_asset("cursor.json"))}


def cursor_name(key):
    if key in ("none","hidden","system.hidden"):
        return "隐藏"
    if key in assets():
        return assets()[key]["name"]
    return (resolve(key) or {}).get("name","系统")


def controls(owner):
    v=owner.values
    form=owner.form
    visible=v["cursor"] not in ("none","hidden","system.hidden")
    def toggle(enabled):
        old=v.get("cursor_hidden_style","system")
        if old in ("hidden","none","system.hidden"):old="system"
        owner._set_scene({"cursor":old if enabled else "none",
                          "cursor_hidden_style":"system" if enabled else v["cursor"]},"切换光标显示")
    owner.check("显示光标","cursor_visible",value=visible,fn=toggle).setObjectName("editor.cursor.visibility")
    form.addSpacing(8)
    if not visible:
        owner.expanded_sections.difference_update(("cursor_advanced","cursor_timing"))
        msg=label("预览和导出都不显示光标。","muted")
        msg.setStyleSheet("font-size:11px;")
        msg.setWordWrap(True)
        form.addWidget(msg)
        return
    owner.stage=Preview(owner)
    form.addWidget(owner.stage)
    form.addSpacing(26)
    section(owner,"光标样式")
    def select(new_key):
        if new_key==v["cursor"]:return
        if new_key in (WHITE,DARK):owner.arrow_variant=new_key
        if owner.settings:owner.settings.setValue("editor/cursor_theme",new_key)
        owner._set_scene(dict(cursor=new_key,cursor_hidden_style="system"),"调整光标样式")
    if v["cursor"] in (DARK,WHITE):owner.arrow_variant=v["cursor"]
    tiles=[]
    for key,asset in assets().items():
        if key==WHITE:continue
        variant=getattr(owner,"arrow_variant",DARK) if key==DARK else key
        b=Tile(owner,variant,asset["name"],v["cursor"]==variant,select)
        b.setObjectName("editor.cursor."+asset["id"])
        tiles.append(b)
    owner.cursor_choices=ChoiceGrid(owner,tiles,"cursor")
    form.addWidget(owner.cursor_choices)
    if v["cursor"] in (DARK,WHITE):
        from .measurements import fit
        form.addSpacing(8)
        layout=row(gap=10)
        name=label("箭头颜色","muted")
        name.setStyleSheet("font-size:12px;font-weight:500;")
        name.setFixedHeight(30)
        layout.addWidget(name,1)
        for key,title,fill in ((DARK,"黑色","#0B1424"),(WHITE,"白色","#FFFFFF")):
            tint_button=Swatch(title,fill,v["cursor"]==key,lambda k=key:select(k),arrow=True)
            layout.addWidget(fit(tint_button,"editor.cursor.tint."+key,28,30))
        form.addLayout(layout)
    form.addSpacing(8)
    owner.slider("大小","cursor_size",.25,6,suffix="×",decimals=2)
    form.addSpacing(8)
    def idle(state):
        delay=v["cursor_idle"] or v["cursor_delay"]
        owner._set_scene(dict(cursor_delay=delay,cursor_idle=delay if state else 0.),"切换静止隐藏")
    owner.check("静止后隐藏","cursor_hide_idle",value=v["cursor_idle"]>0,fn=idle)
    if v["cursor_idle"]:
        form.addSpacing(8)
        owner.slider("静止隐藏延迟","cursor_idle",.2,8,suffix="s",decimals=1)
    separator(owner)
    motion=v["cursor_smoothing"]
    section(owner,"移动手感",("线性" if motion==0 else "灵动") if motion not in (.7,.42,.18) else "")
    form.addWidget(segments([(.7,"平滑",""),(.42,"适中",""),(.18,"快速","")],
                            motion,lambda x:owner._write("cursor_smoothing",x,True),owner))
    if motion==.7:
        form.addSpacing(8)
        detail=tr("质量 %@ · 刚度 %@ · 阻尼 %@")
        detail=detail.replace("%@",f"{v['cursor_mass']:.1f}",1)
        for k in ("cursor_stiffness","cursor_damping"):
            detail=detail.replace("%@",str(math.floor(v[k]+.5)),1)
        if disclosure(owner,"cursor_advanced","高级平滑参数",detail):
            form.addSpacing(4)
            owner.slider("光标质量","cursor_mass",.2,8,decimals=1)
            form.addSpacing(10)
            owner.slider("光标刚度","cursor_stiffness",40,1200)
            form.addSpacing(10)
            owner.slider("光标阻尼","cursor_damping",4,220)
            form.addSpacing(8)
    else:owner.expanded_sections.discard("cursor_advanced")
    separator(owner)
    section(owner,"点击反馈")
    buttons=[]
    for k,title,tip in zip(CLICK_IDS,CLICK_LABELS,CLICK_NAMES):
        b=Tile(owner,k,title,k==v["click"],lambda k:owner._write("click",k,True),click=True)
        b.setToolTip(tr(tip))
        buttons.append(b)
    owner.feedback_choices=ChoiceGrid(owner,buttons,"click")
    form.addWidget(owner.feedback_choices)
    form.addSpacing(8)
    owner.check("按下缩放","cursor_press",refresh=True)
    if v["click"]!="none":
        form.addSpacing(8)
        color_choices(owner)
        form.addSpacing(8)
        owner.slider("不透明度","click_opacity",10,100,suffix="%",mult=100)
        form.addSpacing(8)
        owner.slider("范围","click_scale",.5,2,suffix="×",decimals=2)
    if owner.item and owner.item.get("pointer"):
        separator(owner,16)
        timing(owner)
    else:owner.expanded_sections.discard("cursor_timing")
    left,top,right,_=form.getContentsMargins()
    form.setContentsMargins(left,top,right,24)


def animate(widget):
    widget.elapsed=QElapsedTimer()
    widget.timer=QTimer(widget)
    widget.timer.setTimerType(Qt.TimerType.PreciseTimer)
    widget.timer.setInterval(16)
    widget.timer.timeout.connect(widget.update)


class Preview(QAbstractButton):
    def __init__(self,owner):
        super().__init__()
        self.values=owner.values
        self.model=NativePointer.demo()
        self.setFixedHeight(100)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Fixed)
        self.setObjectName("editor.cursor.preview")
        self.setAccessibleName(tr("播放光标效果示意"))
        self.setToolTip(tr("点击重播"))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        animate(self)
        self.clicked.connect(self.replay)
        self.replay()

    def replay(self):
        self.elapsed.start()
        self.timer.start()
        self.update()

    def paintEvent(self,event):
        v=self.values
        key=v["cursor"]
        asset=assets().get(key,assets()["system"])
        elapsed=self.elapsed.elapsed()*.001
        if elapsed>=1.45:
            self.timer.stop()
            elapsed=1.75
        sample=self.model.evaluate(min(elapsed,1.72),v|{"cursor_idle":0.})
        extent=max(22.,min(48.,29*v["cursor_size"]))
        def offset(i):
            return (asset["offset"][i]+(asset["tip"][i]-.5)*asset["size"][i])*extent/29
        tip=QPointF(offset(0),offset(1))
        click_h=min(38.,extent*.65*v["click_scale"])
        limit=47.-click_h
        shift=0 if v["click"]=="none" else min(limit,max(-limit,tip.y()))-tip.y()
        rect=QRectF(self.rect())
        with QPainter(self) as p:
            p.setRenderHints(QPainter.RenderHint.Antialiasing|QPainter.RenderHint.SmoothPixmapTransform)
            gradient=QLinearGradient(rect.topLeft(),rect.bottomRight())
            wash=QColor(ink.action)
            wash.setAlphaF(.10)
            gradient.setColorAt(0,wash)
            wash=QColor(ink.focus)
            wash.setAlphaF(.025)
            gradient.setColorAt(1,wash)
            shape=shaped(rect,13)
            p.fillPath(shape,gradient)
            p.setClipPath(shape)
            if len(sample)>=10:
                center=rect.center()+QPointF((sample[8]-.5)*min(rect.width(),280.),(sample[9]-.5)*80+shift)
                point=center+tip
                if sample[4]>=0:
                    feedback(p,point,v["click"],sample[4],click_h,tint(resolve(key),v),
                             v["click_opacity"],preview=True)
                source=min((29,36,64),key=lambda w:abs(extent-w))
                factor=2 if self.devicePixelRatioF()>1 or abs(extent-source)>.5 else 1
                img=plate(f"cursor-{asset['index']}-{source}-{factor}x.png")
                side=extent*(source+12)/source
                p.save()
                p.translate(point)
                p.rotate(-math.degrees(sample[3]))
                p.scale(sample[2],sample[2])
                p.drawImage(QRectF(-tip.x()-side/2,-tip.y()-side/2,side,side),img)
                p.restore()
            button_rect=QRectF(rect.width()-34,rect.height()-34,26,26)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(ink.sheet))
            p.drawEllipse(button_rect)
            icon("refresh",15,ink.focus).paint(p,button_rect.adjusted(5.5,5.5,-5.5,-5.5).toRect())


class Tile(QAbstractButton):
    def __init__(self,owner,key,title,chosen,on_click,click=False):
        super().__init__()
        self.values=owner.values
        self.key=key
        self.is_feedback=click
        self.chosen=chosen
        self.setText(tr(title))
        self.setCheckable(True)
        self.setChecked(chosen)
        self.setAccessibleName(tr(title))
        self.setToolTip(tr(title))
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clicked.connect(lambda:on_click(key))
        if click:animate(self)

    def enterEvent(self,event):
        if self.is_feedback and self.key!="none":
            self.elapsed.start()
            self.timer.start()
        super().enterEvent(event)

    def leaveEvent(self,event):
        if self.is_feedback:self.timer.stop()
        super().leaveEvent(event)

    def paintEvent(self,event):
        r=QRectF(self.rect())
        with QPainter(self) as p:
            p.setRenderHints(QPainter.RenderHint.Antialiasing|QPainter.RenderHint.SmoothPixmapTransform)
            if not self.isEnabled():p.setOpacity(.44)
            fill=QColor(ink.action if self.chosen else ink.title)
            fill.setAlphaF(.10 if self.chosen else .035)
            p.fillPath(shaped(r,11),fill)
            if self.chosen:
                p.strokePath(shaped(r.adjusted(.625,.625,-.625,-.625),10.375),
                             QPen(QColor(ink.action),1.25))
            center=QPointF(r.center().x(),(r.height()-15)/2)
            if self.is_feedback:
                if self.timer.isActive() and self.elapsed.elapsed()>=560:
                    self.timer.stop()
                name="ripple" if self.key=="ring" else self.key
                value=tint(resolve(self.values["cursor"]),self.values)
                if name=="none" or (not self.timer.isActive() and value.upper()=="#EDA647"):
                    img=native("click-"+name,self.devicePixelRatioF())
                    p.drawImage(QRectF(center.x()-15,center.y()-15,30,30),img)
                else:
                    phase=self.elapsed.elapsed()/550 if self.timer.isActive() else .25
                    feedback(p,center,self.key,phase,16,value,1.,preview=True)
            else:
                index=assets()[self.key]["index"]
                image=plate(f"cursor-{index}-29-{2 if self.devicePixelRatioF()>1 else 1}x.png")
                p.drawImage(QRectF(round(center.x()-20.5),round(center.y()-20.5),41,41),image)
            p.setPen(QColor(ink.focus if self.chosen else ink.secondary))
            f=font(11)
            while f.pixelSize()>8 and QFontMetrics(f).horizontalAdvance(self.text())>r.width()-6:
                f.setPixelSize(f.pixelSize()-1)
            p.setFont(f)
            title=p.fontMetrics().elidedText(self.text(),Qt.TextElideMode.ElideRight,self.width()-3)
            p.drawText(QRectF(0,r.height()-20,r.width(),14),CENTER,title)


def section(owner,title,detail=""):
    layout=row(gap=4)
    heading=label(title)
    heading.setStyleSheet("font-size:13px;font-weight:600;")
    heading.setFixedHeight(16)
    layout.addWidget(heading)
    if detail:layout.addWidget(label(detail,"muted"))
    layout.addStretch()
    owner.form.addLayout(layout)
    owner.form.addSpacing(8)


def separator(owner,after=26):
    owner.form.addSpacing(9)
    owner.form.addWidget(line())
    owner.form.addSpacing(after)


def disclosure(owner,key,title,detail):
    from .inspector import _SectionItem
    from .inspector_disclosure import disclosure_button
    from .measurements import data
    pad=data()["gaps"]["expandedButton"]
    expanded=key in owner.expanded_sections
    b=disclosure_button(title,detail,expanded,lambda:owner._open_overview(key,True),
                        triggered=getattr(owner,"disclosure_change",None)==key)
    b.setObjectName("editor.cursor."+key.removeprefix("cursor_"))
    owner.inputs[key]=b
    b.setParent(owner.form.parentWidget())
    owner.form.addItem(_SectionItem(b,pad))
    b.show()
    return expanded


class Swatch(QAbstractButton):
    def __init__(self,title,value,selected,clicked,*,arrow=False,custom=False):
        super().__init__()
        self.value,self.arrow,self.custom=value,arrow,custom
        self.setCheckable(not custom)
        self.setChecked(selected)
        self.clicked.connect(lambda:clicked())
        self.setToolTip(tr(title))
        self.setAccessibleName(tr(title) if arrow or custom else tr("预设颜色：%@").replace("%@",tr(title)))
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        if arrow:self.setFixedSize(28,30)
        else:
            from .button_surfaces import install
            side=28 if custom else 25
            self.setFixedSize(side,side)
            install(self,"toolbarWide",radius=10)

    def paintEvent(self,event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            center=QRectF(self.rect()).center()
            if self.custom:
                gradient=QConicalGradient(center,0)
                for i,k in enumerate(("#FF3B30","#FFCC00","#34C759","#32ADE6","#007AFF","#AF52DE","#FF3B30")):
                    gradient.setColorAt(i/6,QColor(k))
                p.setBrush(gradient)
                p.setPen(Qt.PenStyle.NoPen)
                p.drawEllipse(center,10,10)
                p.setBrush(QColor(self.value or ink.raised))
                size=7 if self.value else 6
                p.drawEllipse(center,size,size)
                if not self.value:icon("plus",10).paint(p,self.rect())
                return
            p.setBrush(QColor(self.value))
            from .editor_tools import chrome
            p.setPen(QPen(QColor(128,128,128,84) if self.arrow else chrome(.12),1 if self.arrow else .5))
            r=9.5 if self.arrow else 8.75
            p.drawEllipse(center,r,r)
            if self.isChecked():
                p.setPen(QPen(QColor(ink.focus if self.arrow else ink.action),1.5))
                p.setBrush(Qt.BrushStyle.NoBrush)
                radius=(13 if self.arrow else self.width()/2)-.75
                p.drawEllipse(center,radius,radius)
                if self.arrow:
                    icon("check",11,"#000000" if self.value=="#FFFFFF" else "#FFFFFF").paint(p,self.rect())


def color_choices(owner):
    current=owner.values["click_color"]
    def changed(c):
        owner._write("click_color",c,True)
    cap=row(gap=4)
    heading=label("颜色")
    heading.setStyleSheet("font-size:12px;font-weight:600;")
    cap.addWidget(heading,1)
    reset=tool("undo","点击颜色：跟随光标主题",lambda:changed(""),25,13)
    reset.setFixedHeight(28)
    reset.setToolTip(tr("恢复光标默认颜色"))
    def reset_tone(custom):
        tone=QColor(ink.title)
        tone.setAlphaF(.62 if custom else .32)
        reset.setIcon(icon("undo",13,tone.name(QColor.NameFormat.HexArgb)))
    reset_tone(current)
    cap.addWidget(reset)
    owner.form.addLayout(cap)
    owner.form.addSpacing(8)
    strip=row(gap=8)
    items=[]
    from .measurements import data
    inset=data()["gaps"]["swatchInset"]
    for title,value in COLORS:
        b=Swatch(title,value,current==value,lambda c=value:changed(c))
        swatch=col(margin=(0,inset,0,28-b.height()-inset))
        swatch.addWidget(b)
        strip.addLayout(swatch)
        items.append(b)
    custom_color=current if current not in dict(COLORS).values() else ""
    def show():
        from .color_palette import color_popover
        def set_value(value):
            owner._write("click_color",value)
            for b in items:b.setChecked(b.value==value)
            pick.value=value if value not in dict(COLORS).values() else ""
            pick.update()
            for b in owner.feedback_choices.buttons:b.update()
            reset_tone(True)
        owner.cursor_palette=color_popover(pick,"自定义点击颜色",tint(resolve(owner.values['cursor']),owner.values),
                                           set_value,settings=owner.settings,doc=owner.doc,action="调整点击动画颜色")
    pick=Swatch("自定义点击颜色",custom_color,False,show,custom=True)
    strip.addWidget(pick)
    strip.addStretch()
    owner.form.addLayout(strip)
    owner.inputs["click_color"]=pick
    owner.inputs["click_reset"]=reset


def adjust_cursor(doc,current,value):
    new=round(max(-1.,min(value,1.)),6)
    with doc.edit("校准光标时间"):
        for c in (*doc.data["clips"],*doc.data.get("recordings",())):
            if not c.get("pointer") or c["pointer"]!=current.get("pointer"):continue
            sid=current.get("source_id")
            if sid and (c.get("source_id") or c.get("recording_id")) not in (None,sid):continue
            c.setdefault("offsets",{})["pointer"]=new
            ref=c.setdefault("sync",{}).setdefault("pointer",{})
            ref.update(sourceStartTime=max(new,0.),startOffset=max(-new,0.))


def timing(owner):
    lead,base=placement(owner.item,"pointer")
    value=round(base-lead,6)
    text="0 ms" if abs(value)<.0005 else tr("提前 %.0f ms" if value>0 else "延后 %.0f ms")%(abs(value)*1000)
    if not disclosure(owner,"cursor_timing","时间对齐",text):return
    def delta(seconds):
        adjust_cursor(owner.doc,owner.item,value+seconds)
        owner.refresh(True)
    control=QWidget()
    control.setFixedHeight(36)
    control.setObjectName("numericStep")
    control.setAccessibleName(tr("光标偏移"))
    control.setAccessibleDescription(f"{value*1000:+.0f} ms")
    c="rgba(127,127,127,18)"
    control.setStyleSheet(f"QWidget#numericStep{{background:{c};border-radius:6px;}}")
    r=row(control,(6,4,4,4),4)
    r.addWidget(label("光标偏移"),1)
    signed=label(f"{value*1000:+.0f} ms")
    signed.setStyleSheet(f"font-size:11px;font-weight:600;background:{c};border-radius:5px;padding:3px 6px;")
    r.addWidget(signed)
    for symbol,step in (("minus",-.01),("plus",.01)):
        tip=tr("减少%@" if step<0 else "增加%@").replace("%@",tr("光标偏移"))
        b=tool(symbol,tip,lambda x=step:delta(x),28,13)
        b.setProperty("motionStepperPart",True)
        b.setEnabled(value<1 if step>0 else value>-1)
        b.setStyleSheet(f"background:{c};border-radius:6px;")
        r.addWidget(b)
        owner.inputs["cursor_"+symbol]=b
    owner.form.addSpacing(4)
    owner.form.addWidget(control)
    owner.form.addSpacing(12)
    r=row(gap=8)
    for title,step in (("提前 0.1 秒",.1),("延后 0.1 秒",-.1)):
        b=button(title,lambda x=step:delta(x))
        b.setFixedHeight(28)
        b.setStyleSheet(f"font-size:12px;font-weight:600;padding:0 9px;border:1px solid {ink.fine};border-radius:8px;")
        r.addWidget(b,1,CENTER)
    owner.form.addLayout(r)
    owner.form.addSpacing(12)
    r=row(gap=4)
    hint=label("光标比画面早出现时选延后","muted")
    hint.setWordWrap(True)
    hint.setStyleSheet("font-size:11px;")
    r.addWidget(hint,1)
    reset=button("归零",lambda:delta(-value))
    reset.setToolTip(tr("归零光标时间偏移"))
    reset.setEnabled(abs(value)>=.0005)
    reset.setFixedSize(44,28)
    r.addWidget(reset)
    owner.inputs["cursor_zero"]=reset
    owner.form.addLayout(r)
    owner.form.addSpacing(8)
