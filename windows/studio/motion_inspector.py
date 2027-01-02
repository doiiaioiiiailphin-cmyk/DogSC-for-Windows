"""Stock motion pages. Layout facts come from mac_metrics and v0.4.3."""
from __future__ import annotations

from PySide6.QtCore import Qt,QTimer,QSignalBlocker
from PySide6.QtGui import QShortcut,QKeySequence
from PySide6.QtWidgets import QWidget,QLabel,QSizePolicy
from engine.native_motion import binding
from formats.optics import enabled,level,strength
from . import movement_edits as ops
from . import lens_inspector as lens
from .lens_edits import Target,summary
from .cursor_inspector import disclosure
from .inspector_cards import segments
from .inspector_tabs import change, replace_body
from .theme import ink,button,tool,icon,label,col,row,tr,panel,line
from .measurements import data,identify,measured,token
from .movement_views import (METRIC,MODES,MovementShelf,Stage,focus_map,compact,reference)
from .zoom_envelope import ZoomEnvelope

def reload(ui,scroll=False):
    QTimer.singleShot(0,ui,lambda:ui.refresh(scroll))


def seconds(value):
    return compact(value)+"s"


def note(ui,text,size=10,lines=1):
    if size==10.5:
        from .measured_text import TextBlock
        item=TextBlock(text,size,lines)
        ui.form.addWidget(item)
        return item
    item=label(text,"muted")
    item.setWordWrap(True)
    item.setFixedHeight((size+3)*lines)
    item.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed)
    item.setStyleSheet(f"font-size:{size}px;")
    ui.form.addWidget(item)
    return item


def setting(ui,label_,key,lo,hi,default,suffix,fn,value,digits=2,short=None):
    ui.slider(label_,key,lo,hi,default,suffix,1,digits,fn=fn,value=value,caption=short)
    return ui.inputs[key]


def open_page(ui):
    ui.doc.choose()
    ui.global_style=len(ui.doc.data["clips"])<=1
    ui.show_page("motion")
    ui.action.emit("selection_only")


def section_end(ui):
    margins=ui.form.contentsMargins()
    ui.form.setContentsMargins(margins.left(),0,margins.right(),1)
    ui.end_section()


def scope(ui):
    if not ui.item or ui.global_style:return tr("全片")
    n=ui.doc.data["clips"].index(ui.item)+1
    return tr("第 %lld 段").replace("%lld",str(n)).replace("%d",str(n))


def tracking(ui,target,follows,description):
    values=target.values
    def choose(key):
        if key!=values["lens_mode"]:
            target.set("tracking",{"lens_mode":key},True,title="切换自动运镜")
    ui.section("运镜风格","zoom",description)
    ui.inputs["lens_mode"]=ui._segments({"classic":"经典","continuous":"连续"},values["lens_mode"],choose)
    if follows and values["lens_mode"]!="classic":
        ui.slider("跟随阈值","lens_threshold",8,38,.22,"%",100,
                  fn=lambda v:target.set("tracking",{"lens_threshold":v},merge="threshold",title="调整跟随阈值"),
                  value=values["lens_threshold"])
        ui.inputs["lens_threshold"].setToolTip(tr("数值越大，鼠标在画面内移动时越不容易带动镜头。"))
    section_end(ui)
    if target.kind=="shot" and target.changed("tracking"):
        ui.form.addSpacing(14 if ui.item["type"]=="zoom" else 10)
        b=ui.inputs["reset_tracking"]=lens.quiet("恢复默认跟随","arrow.counterclockwise",
                                     lambda:target.reset(("tracking",),"恢复默认跟随"))
        ui.form.addWidget(b)


def blur(ui,target):
    v=target.values
    name="motion_blur"
    on=enabled(v,name)
    amount=strength(v,name)
    toggle=ui.check("运动模糊","motion_blur_active",value=on,
        fn=lambda flag:target.set(name,level(name,flag,strength(v,name)),True,title="切换运动模糊"))
    identify(toggle,"editor.motion.motionBlur")
    toggle.setToolTip(tr("镜头移动时柔化运动轨迹，停稳后恢复清晰。"))
    if on:
        ui.form.addSpacing(4)
        ui.slider("模糊强度","motion_blur",0,100,.4,"%",100,value=amount,
                  fn=lambda x:target.set(name,level(name,True,x),merge=name,title="调整运动模糊"))
    if target.kind=="shot" and target.changed(name):
        ui.form.addSpacing(10)
        b=ui.inputs["reset_motion_blur"]=lens.quiet("恢复默认运动模糊","arrow.counterclockwise",
                                               lambda:target.reset((name,),"恢复默认运动模糊"))
        ui.form.addWidget(b)


def home(ui):
    form=ui.form
    form.setSpacing(0)
    form.setContentsMargins(16,4,16,18)
    ui.motion_mode=getattr(ui,"motion_mode","zoom")
    def set_mode(key):
        if key==ui.motion_mode:return
        with change(ui,selector,below=True):
            ui.motion_mode=key
            replace_body(ui,keep,{"motion_type":selector},lambda:_motion_body(ui))
    selector=ui.inputs["motion_type"]=segments([("zoom","缩放","scope"),("tilt","屏幕 3D","cube.transparent")],ui.motion_mode,set_mode,ui)
    form.addWidget(selector)
    form.addSpacing(10)
    keep=form.count()
    _motion_body(ui)


def _motion_body(ui):
    form=ui.form
    mode=ui.motion_mode
    if mode=="zoom":
        ui.stage=ui.inputs["shelf"]=MovementShelf(ui)
        form.addWidget(ui.stage)
        form.addSpacing(6)
    else:
        ui.stage=ui.inputs["screen_stage"]=Stage(ui)
        form.addWidget(ui.stage)
        form.addSpacing(10)
        box=QWidget()
        box.setObjectName("motion-add-box")
        box.setStyleSheet(f"QWidget#motion-add-box{{background:{ink.control};border-radius:12px;}}")
        inner=col(box,11)
        b=ui.inputs["add_tilt"]=lens.quiet("在播放头添加屏幕 3D","plus.circle.fill",lambda:ui.place_movement("tilt",ui.doc.position))
        identify(b,"editor.motion.add-at-playhead")
        b.setProperty("sourceSize",11)
        b.setProperty("sourceWeight",600)
        b.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        for key in (Qt.Key.Key_Return,Qt.Key.Key_Enter):
            shortcut=QShortcut(QKeySequence(key),b)
            shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
            shortcut.setAutoRepeat(False)
            shortcut.activated.connect(b.click)
        inner.addWidget(b)
        form.addWidget(box)
    if mode in ui.doc.data["hidden"]:
        def show():
            ui.doc.data["hidden"].remove(mode)
            host=ui.window()
            host.timeline.extra.add(mode)
            host.reflow()
            reload(ui,True)
        if mode=="zoom":
            form.addSpacing(14)
            bar=row(margin=(10,8,10,8),gap=10)
            eye=QLabel()
            eye.setPixmap(icon("eye.slash",14).pixmap(14,14))
            bar.addWidget(eye)
            bar.addWidget(label("运镜轨道已隐藏","muted"),1)
            b=lens.quiet("显示","",show)
            b.setToolTip(tr("显示运镜轨道"))
            identify(b,"editor.inspector.zoom.show-track")
            bar.addWidget(b)
            form.addLayout(bar)
        elif any(e["type"]=="tilt" for e in ui.doc.data["effects"]):
            form.addSpacing(10)
            form.addWidget(lens.quiet("显示屏幕 3D 轨道","eye",show))
    form.addSpacing(14 if mode=="zoom" else 10)
    detail=scope(ui)
    target=Target(ui,"programme" if ui.global_style else "segment",ui.item)
    ui.section("新建片段","plus",detail)
    setting(ui,"过渡时长","default_zoom_transition",0,3,.7,"s",
            lambda v:ui._write("default_zoom_transition",v),ui.values["default_zoom_transition"])
    section_end(ui)
    form.addSpacing(10)
    tracking(ui,target,mode=="zoom",detail)
    form.addSpacing(10)
    blur(ui,target)
    form.addSpacing(10)
    ui._overview_row("screenEffects",summary(ui.doc.data,ui.values,not ui.global_style),expand=8)


def shot_page(ui):
    item=ui.item
    kind=item["type"]
    video=kind=="zoom" and item.get("target")=="video"
    ui.motion_mode=kind
    ordered=sorted((e for e in ui.doc.data["effects"] if e["type"]==kind),key=lambda x:x["start"])
    title="缩放动画 %d" if kind=="zoom" else "屏幕 3D %d"
    ui.title.setText(tr(title).replace("%d",str(ordered.index(item)+1)))
    lens.breadcrumb(ui,"运镜",lambda:open_page(ui))
    ui.form.setSpacing(0)
    ui.form.setContentsMargins(16,4,16,METRIC["pageBottom"])
    tabnames={"framing":"构图","timing":"过渡"}
    if not video:tabnames["effects"]="画面效果"
    tab=getattr(ui,"shot_page","framing")
    if tab not in tabnames:tab="framing"
    ui.shot_page=tab
    if not hasattr(ui,"_shot_offsets"):
        ui._shot_offsets={}
    def choose(t):
        if ui.shot_page!=t:
            with change(ui,group):
                positions=ui._shot_offsets
                positions[kind,ui.shot_page]=ui.viewport.verticalScrollBar().value()
                ui.shot_page=t
                ui.compare_button.hide()
                ui.compare_button.setChecked(False)
                ui.compare_gap.changeSize(0,0)
                ui.header_layout.invalidate()
                ui.stage=None
                replace_body(ui,0,{"motion_pages":group},lambda:_shot_body(ui,ordered,video),
                             offset=positions.get((kind,t),0))
    tabs=ui.shot_bar=panel()
    tabs.setFixedHeight(46)
    group=ui.inputs["motion_pages"]=segments([(k,v,"") for k,v in tabnames.items()],tab,choose,ui)
    for b in group.buttons.values():identify(b,"editor.motion.pages")
    col(tabs,margin=(16,8,16,8)).addWidget(group)
    ui.layout().insertWidget(ui.layout().indexOf(ui.viewport),tabs)
    tabs.show()
    _shot_body(ui,ordered,video)


def _shot_body(ui,ordered,video):
    item=ui.item
    kind=item["type"]
    tab=ui.shot_page
    if tab=="effects":
        lens.controls(ui,"shot")
        return
    target=Target(ui,"shot",item)
    if tab=="timing" and not video:
        blur(ui,target)
        ui.form.addSpacing(10)
    if kind=="zoom":
        if tab=="timing":zoom_timing(ui,ordered)
        else:zoom_framing(ui,target,video)
        ui.form.addSpacing(18)
        drop=ui.inputs["delete_movement"]=button("删除片段",lambda:ui.action.emit("delete"),"trash","danger",14)
        drop.setFixedHeight(30)
        drop.setStyleSheet(f"text-align:right;padding:0 11px;color:{ink.signal};font-size:13px;font-weight:500;")
        ui.form.addWidget(drop)
    else:
        from .tilt_inspector import screen
        screen(ui,target,tab)


def zoom_framing(ui,target,video):
    e=ui.item
    auto=e.get("automatic",False)
    if not video:
        def switch(enabled):
            if enabled!=auto:ops.edit(ui,"automatic",enabled,title="调整缩放",refresh=True,merge=False)
        ui.inputs["origin"]=ui._segments({True:"自动跟随",False:"手动定位"},auto,switch)
        ui.form.addSpacing(10)
    push=e.get("pace")=="push"
    default=ui.doc.data["style"].get("default_zoom_scale") or (ui.settings.value("editor/zoomCreationScale",1.6,type=float) if ui.settings else 1.6)
    def scale(v):
        ops.edit(ui,"scale",v)
        if ui.settings:ui.settings.setValue("editor/zoomCreationScale",v)
    setting(ui,"终点比例" if push else "放大比例","scale",1,6,default,"×",scale,e.get("scale",1.6),short="终点" if push else "放大")
    ui.form.addSpacing(14)
    if video or any(v["type"]=="video" for v in ui.doc.data["effects"]):
        ui.section("缩放对象","zoom")
        def choose(video):
            with ui.doc.edit("调整缩放"):
                if video:e.update(target="video",automatic=False)
                else:e.pop("target",None)
            reload(ui,True)
        ui.inputs["zoom_target"]=ui._segments({False:"主画面",True:"叠加视频"},video,choose)
        section_end(ui)
        ui.form.addSpacing(14)
    if video and not reference(ui,ui.doc.position):
        note(ui,"此处没有可缩放的叠加视频",11)
    else:focus_map(ui)
    if not video and auto:
        ui.form.addSpacing(14)
        pointer_note(ui,"录制鼠标位置 · 调整焦点切换为手动定位")
        ui.form.addSpacing(14)
        tracking(ui,target,True,tr("当前缩放"))

def pointer_note(ui,text,*,inside=False):
    info=QWidget()
    info.setObjectName("motion-pointer-note")
    if inside:
        from .measured_text import TextBlock
        box=row(info,(0,2,0,2),9)
        mark=QLabel()
        mark.setFixedSize(16,16)
        mark.setPixmap(icon("cursorarrow.motionlines",16,ink.mark).pixmap(16,16))
        box.addWidget(mark,0,Qt.AlignmentFlag.AlignTop)
        lines=2 if ink.language=="zh" else 3
        msg=TextBlock(text,12,lines)
        box.addWidget(msg,1)
        info.setFixedHeight(msg.height()+4)
        ui.form.addWidget(info)
        return
    info.setStyleSheet(f"QWidget#motion-pointer-note{{background:{ink.control};border-radius:12px;}}")
    box=row(info,(13,0,12,0),10)
    mark=QLabel()
    mark.setPixmap(icon("cursorarrow.motionlines",14,ink.secondary).pixmap(14,14))
    box.addWidget(mark)
    msg=label(text,"muted")
    msg.setWordWrap(True)
    msg.setStyleSheet("font-size:12px;")
    box.addWidget(msg,1)
    lines=1 if text=="录制鼠标位置 · 调整焦点切换为手动定位" else 2
    if ink.language=="en":lines+=1
    info.setFixedHeight(20+16*lines)
    ui.form.addWidget(info)


def timing_step(ui,title,key,lo,hi):
    from .inspector import ValueBox
    from .measurements import field
    from PySide6.QtWidgets import QAbstractSpinBox
    clip=ui.item
    value=clip["start"] if key=="start" else ops.body(clip)
    slot=QWidget()
    slot.setObjectName("motion-step")
    slot.setAccessibleName(tr(title))
    slot.setFixedHeight(METRIC["stepHeight"])
    slot.setStyleSheet(f"QWidget#motion-step{{background:{ink.control};border-radius:7px;}}")
    h=row(slot,(6,0,2,0),4)
    lab=label(title)
    lab.setStyleSheet("font-size:11px;")
    h.addWidget(lab,1)
    editor=ui.inputs["edit_"+key]=ValueBox()
    editor.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
    editor.setAccessibleName(tr("编辑")+tr(title))
    editor.setSuffix("s")
    editor.setDecimals(3)
    editor.setRange(lo,hi)
    editor.setValue(value)
    editor.setFixedSize(*field(title,editor.text(),max(44,editor.fontMetrics().horizontalAdvance(editor.text())+12)))
    editor.setStyleSheet(f"background:{ink.hover};border-radius:7px;padding:0 5px;font-size:13px;")
    editor.setToolTip(tr("点击输入%@").replace("%@",tr(title)))
    editor.setKeyboardTracking(False)
    editor.setAlignment(Qt.AlignmentFlag.AlignCenter)
    h.addWidget(editor)
    # The original EditorNumericStepControl exposes one accessible group.
    # Its internal 28-point buttons are three points apart.
    h.addSpacing(max(0,METRIC["stepTail"]+44-editor.width()-65))
    steps=row(gap=3)
    def set_value(v):
        ops.edit(ui,key,v,title="调整缩放时间",refresh=True,merge=False)
    editor.valueChanged.connect(set_value)
    for delta,mark in [(-.1,"minus"),(.1,"plus")]:
        change=max(lo,min(hi,value+delta))
        adjusted=binding(ui.doc.data,clip,ui.doc.position,key,change) or clip
        result=adjusted["start"] if key=="start" else ops.body(adjusted)
        b=ui.inputs[mark+"_"+key]=tool(mark,tr("减少%@" if delta<0 else "增加%@").replace("%@",tr(title)),lambda v=result:set_value(v),28,13)
        b.setProperty("motionStepperPart",True)
        b.setEnabled((value-result>.0001) if delta<0 else (result-value>.0001))
        b.setStyleSheet(f"background:{ink.hover};border-radius:6px;padding:0;")
        steps.addWidget(b)
    h.addLayout(steps)
    ui.form.addWidget(slot)


def zoom_timing(ui,ordered):
    e=ui.item
    pace=e.get("pace","hold")
    ui.section("缩放曲线","speed")
    def change(key):
        if pace!=key:ops.edit(ui,"pace",key,refresh=True,merge=False)
    ui.inputs["pace"]=ui._segments(MODES,pace,change)
    curve=ui.inputs["envelope"]=ZoomEnvelope(ui)
    ui.form.addWidget(curve)
    sample=curve.sample() or {}
    requested=sample.get("transition")
    if pace!="pull":
        save=ui.form
        ui.form=col(margin=(0,4,0,0),gap=4)
        save.addLayout(ui.form)
        default=ui.doc.data["style"].get("default_zoom_transition",.7)
        for i,(key,prior,short) in enumerate((("transition","preferred_enter","进入"),("exit_transition","preferred_exit","退出"))):
            if i==0 and pace!="hold":continue
            value=requested[3+i] if requested else e.get(prior,e.get(key,default))
            bar=setting(ui,short+"时长",key,0,3,default,"s",
                        lambda v,k=key:ops.edit(ui,k,v),value,short=short)
            bar.sliderReleased.connect(lambda:reload(ui,True))
        ui.form=save
    else:ui.form.addSpacing(METRIC["pullGap"]-ui.form.spacing())
    if pace=="push":
        text=tr("整段从 %@ 缓缓推进至 %@（退出设 0s 可保持到结尾）")
        text=text.replace("%@",compact(sample.get("priorScale",1))+"×",1).replace("%@",compact(e.get("scale",1.6))+"×",1)
        note(ui,text,11,2 if ink.language=="en" else 1)
    if pace=="pull":
        note(ui,"先聚焦，再沿整段拉回原景。拖动曲线上的圆点调整起始倍率。",11,2)
    elif requested and any(abs(requested[i]-requested[i+3])>.001 for i in range(3)):
        note(ui,"已按可用时间适配",11)
        note(ui,tr("实际进入 %@ · 退出 %@").replace("%@",seconds(requested[0]),1).replace("%@",seconds(requested[1]),1),11)
        note(ui,"保留上方设定；片尾前完成退出，相邻动画紧接时连续衔接。",11,2)
    else:note(ui,"设定时长均可完整播放。")
    def apply_all():
        with ui.doc.edit("将倍率应用到全部缩放"):
            for shot in ordered:shot["scale"]=e["scale"]
    b=ui.inputs["apply_scale"]=lens.quiet("将倍率应用到全部缩放","square.stack.3d.up",apply_all)
    b.setEnabled(len(ordered)>1)
    b.setToolTip(tr("应用倍率到全部缩放"))
    ui.form.addWidget(b)
    section_end(ui)
    ui.form.addSpacing(14)
    outset=data()["gaps"]["expandedButton"]
    ui.section("",outset=outset)
    details=tr("开始 %@ · 范围 %@").replace("%@",seconds(e["start"]),1).replace("%@",seconds(ops.body(e)),1)
    if disclosure(ui,"shot_timing","片段时间",details):
        ui.form.setSpacing(METRIC["stepGap"])
        timing_step(ui,"开始位置","start",0,max(ui.doc.duration-.16,0.))
        ui.form.addSpacing(9-METRIC["stepGap"])
        timing_step(ui,"片段长度","duration",.16,max(ui.doc.duration,.16))
        ui.form.setContentsMargins(outset,0,outset,9)
        ui.end_section()
    else:section_end(ui)
