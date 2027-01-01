"""Screen effects using the original editor's scope, texture renderer and controls."""
from __future__ import annotations

import time
from PySide6.QtCore import Qt, QTimer, QRectF, QSize
from PySide6.QtGui import QPainter, QColor, QPen
from PySide6.QtWidgets import QAbstractButton, QWidget, QSizePolicy

from engine.geometry import source_time
from engine.sync import stamp
from engine.native_motion import texture
from formats.optics import enabled, strength, level
from ui_motion import reduced, Motion, continuous
from .document import clip_at
from .button_surfaces import install
from .measurements import data as measurements,fit,token,field
from .inspector_cards import covered
from .lens_edits import (Target, APPEARANCE, compare, component, shots, remove_range)
from .theme import button, col, row, tool, label, glyph, tr, ink, font


def comparison_button(ui):
    b=button("对比原画")
    b.setCheckable(True)
    b.setObjectName("editor.effects.compare")
    b.setToolTip(tr("只在监视器里隐藏景深、暗角和质感，保留运镜。"))
    b.setFixedHeight(26)
    b.setStyleSheet(f"""
        QPushButton {{border:none;background:transparent;font-size:12px;font-weight:500;
                    color:{ink.secondary};padding:0 7px;border-radius:7px;}}
        QPushButton:hover {{background:{ink.hover};}}
        QPushButton:checked {{color:{ink.action};background:{ink.down};}}
    """)
    def toggle(on):
        title=tr("返回效果" if on else "对比原画")
        b.setText(title)
        b.setAccessibleName(title)
        fit(b,"editor.effects.compare",b.fontMetrics().horizontalAdvance(title)+14,26)
        compare(ui,on)
    b.toggled.connect(toggle)
    b.ensurePolished()
    toggle(False)
    return b


def breadcrumb(ui,title,callback):
    ui.parent_target=callback
    b=ui.parent_page
    b.setText(tr(title))
    b.setAccessibleName(b.text())
    ui.header_layout.setSpacing(measurements()["gaps"]["back"])
    b.setFixedSize(measurements()["parents"].get(b.text(),b.fontMetrics().horizontalAdvance(b.text())+11),26)
    ui.parent_arrow.show()
    b.show()

class TextureTile(QAbstractButton):
    def __init__(self,key,title,grid):
        super().__init__(grid)
        self.key=key
        self.grid=grid
        self.image=None
        self.setObjectName("editor.motion.texture."+key)
        self.setCheckable(True)
        self.setChecked(key==grid.target.values["texture"])
        self.setText(tr(title))
        self.setAccessibleName(self.text())
        self.setToolTip(tr("再次点按恢复原画") if self.isChecked() else self.text())
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.clicked.connect(self.select)
        self.hover=Motion(self,"micro",lambda _:self.update())
        self.timer=QTimer(self)
        self.timer.setInterval(65)
        self.timer.timeout.connect(self.tick)

    def select(self,checked):
        self.grid.set_texture(self.key if checked else "none")

    def enterEvent(self,event):
        super().enterEvent(event)
        self.hover.play(1.)
        if not reduced() and self.window().isActiveWindow():
            self.start=time.monotonic()
            self.timer.start()

    def leaveEvent(self,event):
        super().leaveEvent(event)
        self.hover.play(0.)
        if self.timer.isActive():
            self.timer.stop()
            self.draw_preview()

    def hideEvent(self,event):
        self.timer.stop()
        super().hideEvent(event)

    def tick(self):
        if reduced() or not self.window().isActiveWindow() or not self.underMouse():
            self.timer.stop()
            self.draw_preview()
        else:
            self.draw_preview(time.monotonic()-self.start)

    def draw_preview(self,elapsed=0.):
        frame=self.grid.frame
        self.image=texture(frame,self.key,elapsed) if frame is not None else None
        self.update()

    def paintEvent(self,event):
        p=QPainter(self)
        p.setRenderHints(QPainter.RenderHint.Antialiasing|QPainter.RenderHint.SmoothPixmapTransform)
        rect=QRectF(0,0,self.width(),self.height()-19)
        selected=self.isChecked()
        shape=continuous(rect,8)
        p.save()
        p.setClipPath(shape)
        p.fillRect(rect,ink.inset)
        if self.image is not None:covered(p,rect,self.image)
        else:glyph(p,"image",QRectF(rect.center().x()-9,rect.center().y()-9,18,18),ink.mark)
        p.restore()
        stroke=2 if selected else 1
        color=QColor(ink.focus if selected else ink.title)
        if not selected:color.setAlphaF(.1)
        p.strokePath(continuous(rect,8,stroke),QPen(color,stroke))
        if selected:
            circle=QRectF(rect.right()-20,4,16,16)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(ink.focus))
            p.drawEllipse(circle)
            glyph(p,"check",circle.adjusted(3,3,-3,-3),"#FFFFFF")
        p.setPen(QColor(ink.focus if selected else ink.secondary))
        f=font(11)
        f.setWeight(f.Weight.DemiBold)
        p.setFont(f)
        if p.fontMetrics().horizontalAdvance(self.text())>self.width():
            f.setPixelSize(10)
            p.setFont(f)
        p.drawText(QRectF(0,rect.bottom()+5,self.width(),14),Qt.AlignmentFlag.AlignCenter,self.text())
        if (self.isDown() or self.hover.current>0.) and self.isEnabled():
            wash=QColor(ink.title)
            wash.setAlphaF(token("EditorStateWash","pressed") if self.isDown() else
                           token("EditorStateWash","hover")*self.hover.current)
            p.fillPath(continuous(QRectF(self.rect()),int(token("EditorInterfaceRadius","control"))),wash)
        p.end()


class TextureGrid(QWidget):
    """One debounced read for all six previews. The playhead and history stay untouched."""
    def __init__(self,target):
        from .inspector import TEXTURES
        super().__init__()
        self.target=target
        self.ui=ui=target.owner
        self.samples=getattr(ui.window(),"samples",None)
        self.frame=None
        self.request=None
        self.last_time=None
        self.tiles=[TextureTile(k,t,self) for k,t in TEXTURES.items() if k!="none"]
        for b in self.tiles:ui.inputs["texture_"+b.key]=b
        self.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Fixed)
        self.debounce=QTimer(self)
        self.debounce.setInterval(90)
        self.debounce.setSingleShot(True)
        self.debounce.timeout.connect(self.prepare)
        if self.samples:self.samples.ready.connect(self.loaded)
        monitor=getattr(ui.window(),"monitor",None)
        if monitor:monitor.position.connect(self.position)
        self.position(ui.doc.position)

    def position(self,t):
        if t!=self.last_time:
            self.last_time=t
            self.request=None
            self.debounce.start()

    def prepare(self):
        doc=self.ui.doc
        c=clip_at(doc.data,self.last_time)
        if not c or not c.get("path") or not self.samples:
            self.show_frame(None)
            return
        width=c.get("source_width") or c.get("width") or doc.data["width"]
        height=c.get("source_height") or c.get("height") or doc.data["height"]
        scale=min(420/max(1,width),256/max(1,height))
        src=source_time(c,self.last_time)
        clock=stamp(c,"path",src)
        self.request=(c["path"],max(0.,clock),max(1,round(width*scale)),max(1,round(height*scale)))
        self.loaded()

    def loaded(self):
        if self.request is None:return
        frame=self.samples.get(*self.request)
        if frame is None:
            key=(self.request[0],round(self.request[1],2),*self.request[2:],None)
            if key not in self.samples.cache:return
        self.request=None
        self.show_frame(frame)

    def show_frame(self,frame):
        self.frame=frame
        for item in self.tiles:item.draw_preview()

    def set_texture(self,name):
        self.target.set("texture",dict(texture=name),True,title="调整镜头质感")

    def sizeHint(self):
        return QSize(240,round(2*((290-16)/3/1.65+19)+10))

    def resizeEvent(self,event):
        step=(self.width()+8)/3
        dy=(step-8)/1.65+29
        height=round(2*dy-10)
        if self.minimumHeight()!=height:
            self.setFixedHeight(height)
            QTimer.singleShot(0,self,self.ui.adjust_form)
        for i,item in enumerate(self.tiles):
            y,x=divmod(i,3)
            item.setGeometry(round(x*step),round(y*dy),
                             round((x+1)*step)-round(x*step)-8,round((y+1)*dy)-round(y*dy)-10)
        super().resizeEvent(event)

def text_button(title,callback):
    item=button(title,callback)
    item.setFixedHeight(15)
    item.setStyleSheet(f"font-size:12px;font-weight:500;padding:0;color:{ink.focus};")
    return item


def quiet(title,icon,callback):
    b=button(title,callback,icon,"secondary",12)
    b.setFixedHeight(28)
    b.setStyleSheet("font-size:12px;font-weight:500;padding:0;")
    return install(b,"quiet")


def coverage(ui,target):
    kind=target.kind
    if kind=="shot":
        line=row(gap=6)
        changed=any(target.changed(k) for k in APPEARANCE)
        for text,role,style,weight in (("当前运镜","","font-size:12px;font-weight:500;",1),
                ("单独设置" if changed else "沿用默认效果","muted","font-size:11px;",0)):
            item=label(text,role)
            item.setStyleSheet(style)
            item.setFixedHeight(15)
            item.setToolTip(tr("本项目新建的缩放和屏幕 3D 会沿用你上次调整的景深和暗角。"))
            line.addWidget(item,weight)
        ui.form.addLayout(line)
        return
    selected="range" if kind=="range" else target.values["lens_scope"]
    all_title="本段" if kind=="segment" else "全片"
    options={"whole":all_title,"range":"选区","shotsOnly":"仅运镜"}
    ui.inputs["effect_scope"]=ui._segments(options,selected,target.coverage)
    for b in ui.inputs["effect_scope"].buttons.values():
        b.setProperty("accessibilityIdentifier","editor.effects.coverage")
    if kind=="range":
        ui.form.addSpacing(9)
        line=row(gap=8)
        item=target.item
        def seek():
            monitor=ui.window().monitor
            monitor.pause()
            monitor.seek(item["start"]+.5*item["duration"])
        span=ui.inputs["range_center"]=text_button(ui._span(item),seek)
        px=token("EditorTypography","controlLabel")[0]
        span.setStyleSheet(f"font-size:{px}px;font-weight:500;padding:0;color:{ink.action};")
        span.ensurePolished()
        span.setFixedSize(*field("",span.text(),span.sizeHint().width(),15))
        span.setToolTip(tr("定位到选区中间"))
        # The HStack centers on half a point when the label height is odd.
        centered=col(margin=(0,span.height()%2,0,0))
        centered.addWidget(span)
        line.addLayout(centered)
        line.addStretch(1)
        drop=ui.inputs["delete_range"]=tool("trash","删除画面效果",lambda:remove_range(ui,item),24,14)
        line.addWidget(drop)
        ui.form.addLayout(line)
        ui.form.addSpacing(9)
        ui._parameter_note("在时间线上拖动选区或修剪两端。")
    elif selected=="shotsOnly":
        ui.form.addSpacing(9)
        if any(shots(ui.doc.data)):ui._parameter_note("只在屏幕缩放和 3D 运镜期间显示。")
        else:ui._parameter_note(tr("还没有运镜。选「%@」或「选区」就能看到效果。").replace("%@",tr(all_title)))


def depth_controls(ui,target):
    values=target.values
    outer=ui.form
    ui.form=col(gap=4)
    outer.addLayout(ui.form)
    def toggle(k,title,ident,tip):
        on=enabled(values,k)
        control=ui.check(title,k+"_active",value=on,
                fn=lambda checked:target.set(k,level(k,checked,strength(values,k)),True,title=title))
        control.setToolTip(tr(tip))
        control.setObjectName("editor.motion."+ident)
        return on

    def adjust(k,title):
        ui.slider(title,k,0,100,suffix="%",mult=100,value=strength(values,k),
                  fn=lambda value:target.set(k,level(k,True,value),merge=k,title=title))

    if toggle("focus","景深虚化","diagonalFocus","保持焦点清晰，向清晰带两侧逐渐虚化。"):
        angle=values.get("focus_angle")
        def mode_change(key):
            current=values.get("focus_angle")
            last=values["focus_angle_saved"] if current is None else current
            target.set("focus",dict(focus_angle=last if key=="manual" else None,
                                   focus_angle_saved=last),True,title="景深方向")
        group=ui._segments({"automatic":"自动","manual":"手动"},
                           "automatic" if angle is None else "manual",mode_change)
        group.setAccessibleName(tr("景深方向"))
        group.setToolTip(tr("自动跟随屏幕姿态，手动可固定清晰带角度。"))
        ui.inputs["focus_mode"]=group
        if angle is not None:
            ui.slider("景深角度","focus_angle_saved",-90,90,default=-18,suffix="°",value=angle,
                      fn=lambda value:target.set("focus",dict(focus_angle=value,focus_angle_saved=value),
                                                  merge="focus_angle",title="景深角度"))
            ui.inputs["focus_angle"]=ui.inputs["focus_angle_saved"]
        adjust("focus","虚化强度")
    if toggle("vignette","暗角","vignette","保留焦点亮度，向画面四周逐渐压暗。"):
        adjust("vignette","暗角强度")
    ui.form=outer


def texture_controls(ui,target):
    from .inspector import TEXTURES
    current=target.values["texture"]
    ui.section("镜头质感","lens",tr(TEXTURES[current]))
    ui.form.setContentsMargins(0,0,0,1)
    grid=ui.inputs["texture"]=TextureGrid(target)
    ui.form.addWidget(grid)
    if current!="none":
        if current=="macro":ui._parameter_note("焦点附近保持清晰，向外逐渐显出 RGB 像素。")
        for key,title in [("texture_strength","质感强度"),("scanline","扫描线")]:
            if key=="scanline" and current!="crt":continue
            ui.slider(title,key,0,100,suffix="%",mult=100,value=target.values[key],
                      fn=lambda v,k=key,t=title:target.set("texture",{k:v},merge=k,title=t))
        remove=ui.inputs["texture_none"]=text_button("移除质感",lambda:grid.set_texture("none"))
        remove.setObjectName("editor.motion.texture.none")
        ui.form.addWidget(remove,0,Qt.AlignmentFlag.AlignLeft)
    if target.kind=="shot":
        others=list(shots(ui.doc.data))
        if len(others)>1:
            texture_value=component(target.values,"texture")
            uniform=all(x.get("texture_override") and component(x.get("lens",{}),"texture")==texture_value
                        for x in others)
            apply=ui.inputs["apply_texture"]=quiet("已应用到全部运镜" if uniform else "应用到全部运镜",
                                      "square.stack.3d.up",target.apply_texture)
            apply.setEnabled(not uniform)
            apply.setObjectName("editor.motion.texture.applyAll")
            apply.setToolTip(tr("只复制质感设置到已有的屏幕缩放和屏幕 3D，可撤销。"))
            ui.form.addWidget(apply)
    ui.end_section()
    if target.kind=="shot" and any(target.changed(k) for k in APPEARANCE):
        ui.form.addSpacing(16)
        reset=ui.inputs["reset_effects"]=quiet("沿用默认效果","arrow.counterclockwise",
                              lambda:target.reset(APPEARANCE,"沿用默认效果"))
        ui.form.addWidget(reset)


def controls(ui,kind):
    target=Target(ui,kind,ui.item if kind!="programme" else None)
    ui.compare_button.show()
    if kind!="shot":
        ui.form.setSpacing(0)
        ui.form.setContentsMargins(16,4,16,18)
        ui.title.setText(tr("画面效果"))
        if kind=="segment":
            ui._detail_header()
            ui.badge.hide()
            ui.back_target=lambda:ui.show_page("clip")
        elif kind=="range":
            breadcrumb(ui,"画布",ui.home)
    coverage(ui,target)
    ui.compare_gap.changeSize(max(0,measurements()["gaps"]["compare"]-ui.header_layout.spacing()),0)
    ui.header_layout.invalidate()
    gap=int(token("EditorInterfaceSpacing","sectionGap"))
    ui.form.addSpacing(gap)
    depth_controls(ui,target)
    ui.form.addSpacing(gap)
    texture_controls(ui,target)
