"""Camera pages corresponding to EditorInspectorMediaControls.swift."""
from __future__ import annotations

from PySide6.QtCore import Qt, QRectF, QTimer, QSignalBlocker
from PySide6.QtGui import QPainter, QColor
from PySide6.QtWidgets import QAbstractButton, QButtonGroup, QSizePolicy, QWidget

from engine.slots import camera_host
from engine.style import resolved_style
from formats.styles import camera_style, native_camera
from formats.optics import SHAPES
from ui_motion import Motion
from ui_segment import thumb

from .app_dialog import Action, AppDialog
from .camera_layout import (GEOMETRY, SHAPE_ID, adjust_sync, body_end, insert_layout,
                            motion_limits, presets, retime, save_layout, sync_state)
from .cursor_inspector import disclosure
from .editor_tools import EditorActionMenu
from .media import probe
from .overlay_controls import position
from .theme import button, glyph, ink, label, line, row, tool, tr


# MotionInspectorViews.swift:992–999 uses these exact EditorSymbol keys.
MASKS=(("square","square"),("horizontal","rectangle"),("vertical","rectangle.portrait"),
       ("original","aspectratio"),("circle","circle"))


class _MaskIcon(QAbstractButton):
    def __init__(self,shape,symbol):
        super().__init__()
        self.symbol=symbol
        self.setAccessibleName(tr("%@：%@").replace("%@",tr("形状"),1).replace("%@",tr(SHAPES[shape])))
        self.setProperty("glyph",symbol)
        self.setToolTip(tr(SHAPES[shape]))
        self.setCheckable(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setFixedHeight(28)
        self.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed)

    def paintEvent(self,event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            glyph(p,self.symbol,QRectF((self.width()-17)/2,5.5,17,17),
                  ink.title if self.isChecked() else ink.secondary)


class ShapePicker(QWidget):
    def __init__(self,selected,changed):
        super().__init__()
        self.group=QButtonGroup(self)
        self.setFixedHeight(32)
        layout=row(self,2,4)
        self.buttons={}
        self.selected=selected
        self.origin=QRectF()
        self.slide=Motion(self,"standard",lambda _:self.update(),start=1.)
        for key,symbol in MASKS:
            b=_MaskIcon(key,symbol)
            self.group.addButton(b)
            b.setChecked(key==selected)
            self.buttons[key]=b
            layout.addWidget(b,1)
            b.clicked.connect(lambda checked=False,key=key:self.select(key,changed))

    def select(self,key,changed):
        if self.selected==key:
            return
        self.origin=self.presented()
        self.selected=key
        self.slide.play(1.,0.)
        changed(key)

    def presented(self):
        dst=QRectF(self.buttons[self.selected].geometry())
        if self.origin.isEmpty() or self.slide.current==1.:
            return dst
        return QRectF(*(a+(b-a)*self.slide.current for a,b in zip(self.origin.getRect(),dst.getRect())))

    def paintEvent(self,event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(ink.inset))
            p.drawRoundedRect(QRectF(self.rect()),10,10)
            thumb(p,self.presented(),ink.dark)


def aspect(clip):
    if clip and clip.get("camera"):
        try:
            info=probe(clip["camera"])
            return info["width"]/max(1.,info["height"])
        except (OSError,ValueError,RuntimeError):
            pass
    return 16/9


def _later(panel):
    QTimer.singleShot(0,panel,lambda:panel.refresh(True))


def _row_button(title,action,symbol="",quiet=False):
    b=button(title,action,symbol,"",13)
    b.setFixedHeight(28)
    b.setMinimumWidth(0)
    b.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed)
    surface="transparent" if quiet else ink.control
    hover,pressed=(ink.hover,ink.down) if quiet else (ink.cardHover,ink.cardPressed)
    b.setStyleSheet(
        f"QPushButton{{font-size:12px;font-weight:500;padding:0 3px;border-radius:7px;background:{surface};}}"
        f"QPushButton:hover{{background:{hover};}}QPushButton:pressed{{background:{pressed};}}")
    b.setAccessibleName(tr(title))
    return b


def _motion(ui,key,preset=None):
    try:
        insert_layout(ui.doc,key,preset)
    except ValueError as exc:
        ui.info.emit(tr(str(exc)))
        return
    owner=ui.window()
    if hasattr(owner,"changed_selection"):
        owner.changed_selection()
    else:
        ui.selection()


def _layouts(ui,trigger):
    saved=presets(ui.settings)

    def new_layout():
        dialog=AppDialog(ui.window(),"保存布局预设","记录摄像头与画面的构图，之后可在播放头位置复用。同名预设会被替换。",
                         [Action("cancel","取消","cancel"),Action("save","保存","primary",True)],input_text="")
        try:
            action,name=dialog.respond()
            if action=="save":
                save_layout(ui.settings,name,ui.values,ui.doc.data)
        finally:
            dialog.deleteLater()

    choices=[(p["name"],lambda p=p:_motion(ui,"saved",p)) for p in saved]
    if saved:
        choices.append(None)
    choices.append(("存为预设…",new_layout))
    if saved:
        choices.append(None)
        choices.extend((tr("删除“%@”").replace("%@",p["name"]),
                      lambda p=p:save_layout(ui.settings,p["name"],None,ui.doc.data)) for p in saved)
    return EditorActionMenu("我的摄像头布局预设",choices).show_at(trigger,edge="bottom")


def _preset_buttons(ui):
    controls=row(gap=8)
    for kind,title,symbol in (("current","当前","viewfinder"),("fullscreen","全屏","rectangle.fill"),
                              ("inset","画中画","rectangle.on.rectangle")):
        b=_row_button(title,lambda checked=False,key=kind:_motion(ui,key),symbol)
        ui.inputs["camera_add_"+kind]=b
        controls.addWidget(b,1)
    other=tool("ellipsis","我的摄像头布局预设",lambda:_layouts(ui,other),28,13)
    other.setEnabled(ui.settings is not None)
    other.setToolTip(tr("布局预设"))
    ui.inputs["camera_presets"]=other
    controls.addWidget(other)
    ui.form.addLayout(controls)


def _milliseconds(value):
    ms=int(abs(value)*1000+.5)
    return f"{(-ms if value<0 else ms):+d} ms"


def _source_sync(ui):
    state=sync_state(ui.doc)
    anchors=state["anchors"] if state else ()
    offset=state["delta"] if state else 0.
    value=_milliseconds(offset)
    if anchors:
        summary=tr("已应用 %@ · %lld 个分段点").replace("%@",value).replace("%lld",str(len(anchors)))
    elif abs(offset)>=.0005:
        summary=tr("已应用 %@").replace("%@",value)
    else:
        summary=tr("同步正常")
    opened=disclosure(ui,"camera_sync","音画同步",summary)
    owner=ui.window()
    if hasattr(owner,"reflow"):
        def state_changed():
            if "camera_sync" not in ui.expanded_sections:
                owner.timeline.sync_lane.cancel()
            owner.reflow()
            owner.timeline.update()
        ui.inputs["camera_sync"].clicked.connect(state_changed)
    if not opened:
        return
    if not state:
        ui.form.addWidget(label("当前片段没有摄像头，无需同步","muted"))
        return

    def change(mode,step=0.):
        try:
            adjust_sync(ui.doc,mode,step)
        except ValueError as exc:
            ui.info.emit(tr(str(exc)))
        else:
            _later(ui)
            if hasattr(owner,"timeline"):
                owner.timeline.sync_lane.audition(ui.doc.position)

    def nudge(key,title,mode,span):
        r=row(gap=8)
        step=label(title,"muted")
        step.setFixedWidth(36 if ink.language!="en" else 49)
        r.addWidget(step)
        for sign,action,access in ((1,"提前","画面提前 %@"),(-1,"延后","画面延后 %@")):
            b=_row_button(action,lambda checked=False,s=sign:change(mode,span*s))
            b.setAccessibleName(tr(access).replace("%@",tr(title)))
            r.addWidget(b,1)
            ui.inputs["camera_"+key+("_advance" if sign==1 else "_delay")]=b
        ui.form.addLayout(r)

    ui.form.addSpacing(10)
    from .document import clip_at
    clip=clip_at(ui.doc.data,ui.doc.position)
    source=next((r.get("title") for r in ui.doc.data.get("recordings",())
                 if r.get("id")==clip.get("source_id") and r.get("title")),tr("本项目录制"))
    name=label(tr("%@ · 播放头所在片段").replace("%@",source),"muted")
    name.setFixedHeight(15)
    ui.form.addWidget(name)
    ui.form.addSpacing(12)
    header=row(gap=8)
    description=label("这份录制的偏移","muted")
    description.setMinimumWidth(0)
    header.addWidget(description,1)
    header.addWidget(label(value,"small"))
    reset=_row_button("归零",lambda:change("reset"),"arrow.counterclockwise")
    reset.setSizePolicy(QSizePolicy.Policy.Fixed,QSizePolicy.Policy.Fixed)
    reset.setFixedWidth(66)
    reset.setEnabled(abs(offset)>=.0005)
    reset.setToolTip(tr("只归零这份录制的偏移，保留它的分段同步点"))
    ui.inputs["camera_sync_reset"]=reset
    header.addWidget(reset)
    ui.form.addLayout(header)
    ui.form.addSpacing(12)
    nudge("ms","10 ms","nudge",.01)
    ui.form.addSpacing(12)
    nudge("frame","1 帧","nudge",state["frame"])
    ui.form.addSpacing(12)
    note=label("声音比画面先到时选提前","small")
    note.setFixedHeight(14)
    ui.form.addWidget(note)
    ui.form.addSpacing(12)
    ui.form.addWidget(line())
    ui.form.addSpacing(12)
    r=row(gap=8)
    description=label("分段同步点","muted")
    description.setFixedHeight(15)
    r.addWidget(description,1)
    total=_milliseconds(offset+state["correction"])
    r.addWidget(label(tr("%lld 个 · 当前 %@").replace("%lld",str(len(anchors))).replace("%@",total),"small"))
    ui.form.addLayout(r)
    ui.form.addSpacing(11)
    if state["point"]:
        nudge("anchor","10 ms","anchor",.01)
        ui.form.addSpacing(12)
        b=_row_button("删除播放头同步点",lambda:change("remove"))
        b.setStyleSheet(f"color:{ink.signal};font-size:12px;")
    else:
        b=_row_button("在播放头固定同步点",lambda:change("anchor"),"mappin.and.ellipse")
    ui.inputs["camera_sync_point"]=b
    ui.form.addWidget(b)
    ui.form.addSpacing(12)
    note=label("在错位开始前固定一个点，再到错位处调整","small")
    note.setFixedHeight(14)
    ui.form.addWidget(note)


def controls(ui):
    doc=ui.doc.data
    w,h=doc["width"],doc["height"]
    native=native_camera(ui.values,w,h)
    ratio=aspect(ui.item)
    host=camera_host(doc["effects"],ui.doc.position,
                     camera_only_full=native["isFullscreen"] and bool((ui.item or {}).get("camera_only")),
                     canvas_ratio=w/h)
    inset=bool(host and host.get("camera_mode")=="inset")
    shows_shape=inset or not native["isFullscreen"]
    left,top,right,_=ui.page_form.getContentsMargins()
    ui.page_form.setContentsMargins(left,top,right,32 if "camera_sync" in ui.expanded_sections else 24)

    def set_geometry(name,value,rebuild=False):
        current=native_camera(ui.values,w,h)
        current[name]=value
        mapped=camera_style(current,w,h,ratio)
        keys=(*GEOMETRY,"camera_border") if name=="borderWidth" else GEOMETRY
        with ui.doc.edit("调整摄像头",("camera",name,(ui.item or {}).get("id"))):
            for key in keys:
                ui._style_target(key)[key]=ui.values[key]=mapped[key]
        if ui.scope_button:
            ui._update_scope()
        if rebuild:
            _later(ui)

    def section(title,icon):
        ui.end_section()
        # Inspector.section includes the separator in its box. The next
        # native heading starts 24 points below the preceding section.
        ui.form.addSpacing(14 if title=="位置与形状" else 13)
        ui.section(title,icon)

    ui.check("显示摄像头","camera_visible",True,True)
    if native["isHidden"]:
        ui.form.addSpacing(14)
        ui.form.addWidget(_row_button("在播放头添加出现动画",lambda:_motion(ui,"current"),"plus.circle.fill"))
    else:
        section("位置与形状","shape")
        if not inset:
            ui.check("全屏摄像头","camera_fullscreen",False,True)
        if shows_shape:
            point=dict(native["position"])
            def move_camera(x,y):
                point.update(x=x,y=y)
                set_geometry("position",dict(point))
            position(ui,"摄像头位置",edges=True,point=point,on_change=move_camera,
                     keys=("camera_position_x","camera_position_y"))
            def shape(key):
                set_geometry("shape",SHAPES[key],(native["shape"]=="圆形")!=(key=="circle"))
            picker=ShapePicker(next(k for k,x in SHAPES.items() if x==native["shape"]),shape)
            ui.inputs["camera_shape"]=picker
            ui.form.addWidget(picker)

        section("外观","halfCircle")
        if shows_shape:
            ui.form.setSpacing(4)
            ui.slider("摄像头大小","camera_size",5,80,.29,"%",100,value=native["size"],
                      fn=lambda v:set_geometry("size",v),caption="大小")
            if native["shape"]!="圆形":
                ui.slider("圆角程度","camera_roundness",0,100,.5,"%",100,value=native["roundness"],
                          fn=lambda v:set_geometry("roundness",v),caption="圆角")
            ui.slider("摄像头描边","camera_border",0,18,3,caption="描边",fn=lambda v:set_geometry("borderWidth",v))
            ui.slider("摄像头阴影","camera_shadow",0,100,.25,"%",100,caption="阴影")
            ui.form.addSpacing(4)
        ui.check("镜像摄像头","camera_mirror",True)

        section("美颜","person")
        ui.slider("磨皮","camera_beauty",0,100,0,"%",100)
        ui.slider("美白","camera_whitening",0,100,0,"%",100)
        section("在播放头切换布局","layout")
        _preset_buttons(ui)
        ui.end_section()
        ui.form.addSpacing(13)
        if disclosure(ui,"camera_link","缩放联动",f"{native['scaleDuringZoom']:g}×"):
            ui.form.addSpacing(4)
            ui.slider("屏幕放大时的摄像头倍率","camera_zoom",.35,1.25,.7,"×",1.,2)
            ui.form.addSpacing(8)
        ui.form.addSpacing(14)
        xy=native["contentPosition"]
        description=f"{native['contentScale']:g}× · {int(xy['x']*100+.5)}, {int(xy['y']*100+.5)}"
        if disclosure(ui,"camera_framing","蒙版内取景",description):
            from .mask_framing import camera_framing
            ui.form.addSpacing(4)
            camera_framing(ui,native,ratio)
            ui.form.addSpacing(8)
    ui.form.addSpacing(14)
    _source_sync(ui)


def _base(ui):
    ui.doc.choose()
    ui.action.emit("selection_only")
    ui.show_page("camera")


def _motion_header(ui,index):
    if not hasattr(ui,"camera_crumb"):
        from PySide6.QtWidgets import QLabel
        from .theme import icon
        ui.camera_crumb=QWidget()
        layout=row(ui.camera_crumb,gap=3)
        crumb=_row_button("摄像头",lambda:_base(ui),quiet=True)
        crumb.setFixedSize(55 if ink.language=="en" else 48,26)
        layout.addWidget(crumb)
        arrow=QLabel()
        arrow.setFixedWidth(16)
        arrow.setPixmap(icon("chevron",11,ink.mark).pixmap(11,11))
        layout.addWidget(arrow)
        ui.header_layout.insertWidget(1,ui.camera_crumb)
    ui.header_layout.setSpacing(3)
    ui.camera_crumb.show()
    ui.title.setText(tr("摄像运动 %d").replace("%d",str(index)))


def _motion_timing(ui,item,maximum):
    start=item["start"]
    layout=row(gap=4)
    name=label("开始位置","muted")
    name.setStyleSheet("font-size:11px;")
    name.setFixedHeight(14)
    layout.addWidget(name,1)
    clock=label(f"{int(start)//60:02d}:{start%60:05.2f}","muted")
    clock.setStyleSheet("font-size:11px;")
    layout.addWidget(clock)
    ui.form.addLayout(layout)
    body=body_end(item)-start
    hold=label("","muted")
    hold.setFixedHeight(13)
    hold.setStyleSheet("font-size:10px;")

    def update():
        length=body_end(item)-start
        elapsed=length-min(length,item.get("transition",0.))
        hold.setText(tr("过渡完成后保持 %@s").replace("%@",f"{elapsed:.2f}".rstrip("0").rstrip(".")))
        hold.setVisible(elapsed>.01)

    def changed(key,v):
        retime(ui.doc,item,key,v)
        if key=="duration":
            length=body_end(item)-start
            bar=ui.inputs["transition"]
            with QSignalBlocker(bar):
                bar.setMaximum(round(length*100))
                bar.setValue(round(item["transition"]*100))
            with QSignalBlocker(lead):
                lead.setMaximum(length)
                lead.setValue(item["transition"])
        update()

    ui.form.setSpacing(9)
    def time_input():
        fields=ui.form.itemAt(ui.form.count()-1).layout()
        edit=fields.itemAt(fields.count()-1).widget()
        if edit.width()==44:
            edit.setFixedWidth(45)
            fields.itemAt(fields.count()-2).spacerItem().changeSize(7,0)
        return edit

    ui.slider("过渡时长","transition",0,body,ui.doc.data["style"].get("default_zoom_transition",.7),
              "s",1.,2,fn=lambda value:changed("transition",value))
    lead=time_input()
    ui.slider("时长","duration",.08,maximum,max(.5,min(1.2,ui.doc.duration*.15)),
              "s",1.,2,value=body,fn=lambda value:changed("duration",value))
    time_input()
    ui.form.addWidget(hold)
    update()


def motion_controls(ui):
    """MotionInspectorViews.CameraMotionInspector and its base-state navigation."""
    item=ui.item
    index,maximum=motion_limits(item,ui.doc.data["camera_motion"])
    _motion_header(ui,index)
    ui.form.setContentsMargins(16,4,16,18)
    ui.form.setSpacing(12)
    ui.section("目标状态","target")
    visible=item.get("opacity",1.)>.001
    shown=ui.check("显示摄像头","camera_visible",value=visible,
                   fn=lambda on:ui._write("opacity",1. if on else 0.,True))

    def opacity(v):
        ui._write("opacity",v)
        with QSignalBlocker(shown):
            shown.setChecked(v>.001)
        if visible!=(v>.001) and not ui.inputs["opacity"].isSliderDown():
            _later(ui)

    ui.slider("不透明度","opacity",0,100,1.,"%",100,fn=opacity)
    ui.inputs["opacity"].sliderReleased.connect(
        lambda:_later(ui) if visible!=(item.get("opacity",1.)>.001) else None)
    shape=item.get("shape","square")
    if visible:
        def set_layout(layout):
            data=ui.doc.data
            base=native_camera(resolved_style(data),data["width"],data["height"])
            ui._write("shape","fullscreen" if layout=="fullscreen" else SHAPE_ID[base["shape"]],True)
        segments=ui._segments({"shape":"形状","fullscreen":"全屏"},
                              "fullscreen" if shape=="fullscreen" else "shape",set_layout)
        segments.setProperty("accessibilityIdentifier","camera-motion.layout")
        ui.inputs["camera_motion_layout"]=segments
        if shape!="fullscreen":
            picker=ShapePicker(shape,lambda key:ui._write("shape",key,(key=="circle")!=(shape=="circle")))
            ui.inputs["camera_motion_shape"]=picker
            ui.form.addWidget(picker)
            ui.section("位置与尺寸","move")
            position(ui,"目标位置",edges=True,initial=(.86,.82))
            ui.slider("目标大小","size",5,100,.35,"%",100)
            if shape!="circle":
                ui.slider("圆角","roundness",0,100,.5,"%",100)
    else:
        note=label("原地淡出","muted")
        note.setStyleSheet("font-size:10px;")
        ui.form.addWidget(note)
    ui.section("动画时间","clock")
    _motion_timing(ui,item,maximum)
    ui.end_section()
    footer=row(gap=8)
    back=_row_button("返回摄像头初始状态",lambda:_base(ui),"chevron.left")
    back.setFixedWidth(200 if ink.language=="en" else 150)
    footer.addWidget(back)
    footer.addStretch(1)
    remove=tool("trash","删除该动画",lambda:ui.action.emit("delete"),28,14,ink.signal)
    footer.addWidget(remove)
    ui.inputs.update(camera_base=back,camera_motion_delete=remove)
    ui.form.addLayout(footer)

