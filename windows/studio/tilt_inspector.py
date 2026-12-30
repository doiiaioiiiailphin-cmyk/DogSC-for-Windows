"""ScreenMotionTargetInspector. The source project supplies poses and editing rules."""
from __future__ import annotations

import math
from PySide6.QtCore import Qt, QRectF, QPointF, QSignalBlocker
from PySide6.QtGui import QPainter, QPen, QColor, QTransform
from PySide6.QtWidgets import QWidget, QLabel, QSizePolicy
from engine.drawing import Shadow
from engine.geometry import screen_projection
from engine.native_motion import geometry, binding
from ui_motion import continuous
from . import movement_edits as ops
from .measurements import identify, data
from .movement_views import METRIC, CENTER, Scrub, alpha, color, face, focus_map, compact
from .theme import ink, glyph, button, tool, label, row, col, tr
from .motion_inspector import tracking, setting, note, disclosure, open_page, section_end, reload

POSES=("左倾","右倾","俯视","正面")
AXES=(("pitch","3D 倾斜 X 角度"),("yaw","3D 倾斜 Y 角度"),("roll","平面旋转角度"))


def _pose(item,dx=0.,dy=0.):
    return geometry(item.get("pitch",0.),item.get("yaw",0.),dx,dy,tilt=True)


def _preset(values):
    return POSES[int(values[5])] if values[5]>=0 else None


def _summary(e):
    s=tr("Z %@ · 透视 %@")
    return s.replace("%@",compact(e.get("roll",0.),1)+"°",1).replace("%@",compact(e.get("perspective",.65)),1)


def _card_transform(pitch,yaw,roll,width,mx,my,height=None):
    # Keep Z through both rotations, then project once like the main canvas.
    # ScreenProjection measures camera distance in half-diameters.
    height=width if height is None else height
    card=QRectF(-width/2,-height/2,width,height)
    turn=screen_projection(card,pitch,yaw,roll,2*.6)
    return turn*QTransform.fromTranslate(mx,my)


class TiltMap(QWidget):
    def __init__(self,ui):
        super().__init__()
        self.ui=ui
        self.item=ui.item
        self.shadow=Shadow()
        self.drag=None
        self.active=False
        self.setAccessibleName(tr("3D 姿态"))
        identify(self,"screen-motion.tilt-pad")
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setFixedHeight(METRIC["tilt"])
        self.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Fixed)

    def sync(self):
        options=self.ui.inputs.get("tilt_presets")
        selected=_preset(_pose(self.item))
        if options and selected!=options.selected:
            options.group.setExclusive(False)
            for k,control in options.buttons.items():
                with QSignalBlocker(control):
                    control.setChecked(k==selected)
            options.group.setExclusive(True)
            options.selected=selected
            options.update()
        for field,_ in AXES:
            view=self.ui.inputs.get("axis_"+field)
            if view:view.update()
        details=self.ui.inputs.get("tilt_details")
        if details:
            from .inspector_disclosure import update_detail
            update_detail(details,_summary(self.item))
        control=self.ui.inputs.get("roll")
        if control:control.reflect(self.item.get("roll",0.))
        self.update()

    def rotate(self,**pose):
        if self.ui.doc.locked(self.item):return
        with self.ui.doc.edit("调整屏幕 3D 姿态"):
            if "roll" in pose:
                ops.update(self.ui.doc,self.item,"roll",pose["roll"])
            else:
                ops.update(self.ui.doc,self.item,"tilt_angles",pose.get("pitch",self.item.get("pitch",0.)),
                           pose.get("yaw",self.item.get("yaw",0.)))
        self.sync()

    def select(self,preset):
        i=6+2*POSES.index(preset)
        pitch,yaw=_pose(self.item)[i:i+2]
        self.rotate(pitch=pitch,yaw=yaw)

    def mousePressEvent(self,e):
        if e.button()!=Qt.MouseButton.LeftButton or self.ui.doc.locked(self.item):return
        self.drag=(e.globalPosition(),dict(self.item))
        e.accept()

    def mouseMoveEvent(self,e):
        if self.drag is None:return
        origin,prior=self.drag
        delta=e.globalPosition()-origin
        if not self.active:
            if math.hypot(delta.x(),delta.y())<1.:return
            self.active=True
            self.ui.doc.begin("调整屏幕 3D 姿态")
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
        x,y=_pose(prior,delta.x(),delta.y())[:2]
        self.rotate(pitch=x,yaw=y)
        e.accept()

    def finish(self,cancel=False):
        self.drag=None
        if not self.active:return
        self.active=False
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.ui.doc.commit(cancel=cancel)
        self.update()

    def mouseReleaseEvent(self,e):
        if e.button()==Qt.MouseButton.LeftButton:
            self.finish()
            e.accept()

    def hideEvent(self,e):
        self.finish(True)
        super().hideEvent(e)

    def paintEvent(self,e):
        p=QPainter(self)
        try:
            p.setRenderHints(QPainter.RenderHint.Antialiasing|QPainter.RenderHint.SmoothPixmapTransform)
            bg=continuous(QRectF(self.rect()),10)
            p.setClipPath(bg)
            p.fillPath(bg,color("controlWell"))
            mx,my=self.width()/2.,self.height()/2.
            dots=int((mx-9)/14)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(alpha(ink.title,.16))
            for dx in range(-dots,dots+1):
                for dy in range(-3,4):
                    p.drawEllipse(QPointF(mx+14*dx,my+14*dy-6),.8,.8)
            image=getattr(self.ui.inputs.get("focus_map"),"frame",None)
            ratio=image.width()/max(1,image.height()) if image is not None else 16/9
            width=min(self.width()*.52,77*ratio)
            height=width/ratio
            r=QRectF(-width/2,-height/2,width,height)
            pitch,yaw=_pose(self.item)[:2]
            turn=_card_transform(pitch,yaw,self.item.get("roll",0.),width,mx,(self.height()-25)/2+2,height)
            self.shadow.draw(p,r,6,.45 if ink.dark else .12,5/22,turn)
            p.save()
            p.setWorldTransform(turn)
            mask=continuous(r,6)
            p.setClipPath(mask,Qt.ClipOperation.IntersectClip)
            p.fillPath(mask,color("raised"))
            if image is not None:p.drawImage(r,image)
            else:glyph(p,"display",QRectF(-11,-11,22,22),ink.secondary)
            line=1.5 if self.active else 1.
            outline=mask if self.active else continuous(r,6,1)
            p.strokePath(outline,QPen(color("focus" if self.active else "hairline"),2*line if self.active else line))
            p.restore()
            summary="X "+compact(pitch,0)+"°   Y "+compact(yaw,0)+"°"
            self.setAccessibleDescription(summary)
            caption=summary if self.active else tr("拖动倾斜")
            p.setFont(face(11))
            width=p.fontMetrics().horizontalAdvance(caption)+12
            chip=QRectF(mx-width/2,self.height()-24,width,19)
            p.setBrush(color("controlWell"))
            p.drawRoundedRect(chip,9.5,9.5)
            p.setPen(color("focus" if self.active else "secondary"))
            p.drawText(chip,CENTER,caption)
        finally:
            p.end()


def _value(ui,key,title,value):
    if ui.doc.locked(ui.item):return
    item=ui.item
    with ui.doc.edit(title,("movement",item["id"],key)):
        ops.update(ui.doc,item,key,value)
    pad=ui.inputs.get("tilt_map")
    if pad:pad.sync()


def _control(ui,caption,key,lo,hi,default,suffix,title,current,digits=2):
    return setting(ui,caption,key,lo,hi,default,suffix,lambda v:_value(ui,key,title,v),current,digits)

def _framing(ui,target,limits):
    e=ui.item
    auto=bool(e.get("automatic"))
    has_pointer=any(bool(c.get("pointer")) for c in ui.doc.data["clips"])
    hint=("拖动锚点调整构图，鼠标移出跟随范围后再平移。" if has_pointer else "当前录制没有鼠标轨迹 · 保持固定锚点")
    follow=ui.check("跟随鼠标","pointer_follow",value=auto,
        fn=lambda v:ops.edit(ui,"automatic",v,title="调整屏幕 3D 跟随",refresh=True,merge=False))
    identify(follow,"editor.motion.pointerFollow")
    follow.setEnabled(has_pointer or auto)
    follow.setToolTip(tr(hint))
    ui.form.addSpacing(10)
    tracking(ui,target,auto,tr("当前屏幕 3D"))
    ui.form.addSpacing(10)

    ui.section("空间姿态","cube",outset=data()["gaps"]["expandedButton"])
    _control(ui,"目标大小","scale",.25,4.,limits[2],"×","调整屏幕 3D 大小",e.get("scale",limits[2]))
    map_=ui.inputs["tilt_map"]=TiltMap(ui)
    ui.form.addWidget(map_)
    values=_pose(e)
    ui.inputs["tilt_presets"]=ui._segments({k:k for k in POSES},_preset(values),map_.select)
    line=row(gap=10)
    name=label("旋转","muted")
    name.setFixedWidth(88 if ink.language=="en" else 64)
    name.setStyleSheet("font-size:13px;")
    line.addWidget(name)
    fields=row(gap=6)
    for i,(key,caption) in enumerate(AXES):
        limit=values[i+2]
        field=Scrub(ui,"XYZ"[i],caption,-limit,limit,lambda k=key:e.get(k,0.),
                    lambda v,k=key:map_.rotate(**{k:v}),"°","调整屏幕 3D 姿态")
        ui.inputs["axis_"+key]=field
        fields.addWidget(field,1)
    line.addLayout(fields,1)
    ui.form.addLayout(line)
    # The SwiftUI disclosure has its own vertical stack inside the section.
    # Its first child uses the top inset, not the enclosing section gap.
    nested=col(gap=METRIC["stepGap"])
    ui.form.addLayout(nested)
    ui.form=nested
    if disclosure(ui,"tilt_details","平面旋转与透视",_summary(e)):
        ui.form=col(margin=(0,0,0,8),gap=11)
        nested.addLayout(ui.form)
        if auto:
            dynamic=ui.check("姿态随焦点微倾","dynamic_tilt",value=e.get("dynamic_tilt",False),
                fn=lambda v:ops.edit(ui,"dynamic_tilt",v,title="调整屏幕 3D 姿态",merge=False))
            dynamic.setEnabled(has_pointer)
            dynamic.setToolTip(tr("开启后，3D 倾斜角度会随鼠标焦点轻微摆动"))
        _control(ui,"平面旋转","roll",-values[4],values[4],limits[3],"°","调整屏幕平面旋转",e.get("roll",limits[3]),1)
        _control(ui,"透视强度","perspective",0.,2.,limits[4],"","调整屏幕透视",e.get("perspective",limits[4]))
    ui.form=nested.parent()
    section_end(ui)
    ui.form.addSpacing(14)
    ui.section("取景位置","grid")
    focus_map(ui)
    if auto:
        from .motion_inspector import pointer_note
        pointer_note(ui,hint,inside=True)
    section_end(ui)


def _timing(ui,limits):
    e=ui.item
    ui.section("动画时间","clock")
    pace=e.get("pace","hold")
    ui.inputs["pace"]=ui._segments({"hold":"定格聚焦","push":"缓缓推进"},pace,
        lambda p:ops.edit(ui,"pace",p,title="调整屏幕 3D 节奏",refresh=True,merge=False) if p!=pace else None)
    start=row(gap=0)
    time=max(0.,e["start"])
    stamp=f"{int(time)//60:02d}:{time%60:05.2f}"
    name=label("开始位置","muted")
    name.setFixedHeight(14)
    name.setStyleSheet("font-size:11px;")
    start.addWidget(name)
    start.addStretch(1)
    value=label(stamp,"muted")
    value.setStyleSheet("font-size:11px;")
    value.setFixedHeight(13)
    start.addWidget(value)
    outer=ui.form
    outer.setSpacing(METRIC["tiltStartGap"])
    ui.form=col(gap=9)
    outer.addLayout(ui.form)
    ui.form.addLayout(start)
    length=ops.body(e)
    transition=min(length,e.get("transition",0.))
    default=ui.doc.data["style"].get("default_zoom_transition",.7)
    if pace=="hold":
        _control(ui,"过渡时长","transition",0.,length,default,"s","调整屏幕 3D 过渡",transition)
    _control(ui,"时长","duration",.08,max(.08,limits[0]),limits[1],"s","调整屏幕 3D 时长",length)
    _control(ui,"退场时长","exit_transition",0.,3.,default,"s","调整屏幕 3D 退场",min(3.,max(0.,e.get("exit_transition",0.))))
    if pace=="push":
        note(ui,"开头自动衔接前段或原始画面，整段缓缓推进至终点（退场设 0s 可保持到结尾）",10.5,2 if ink.language=="zh" else 3)
    elif length-transition>.01:
        note(ui,tr("过渡完成后保持 %@s").replace("%@",compact(length-transition)))
    ui.form=outer
    section_end(ui)
    ui.form.addSpacing(14)
    ui.section("画外入场","move")
    ui.inputs["screen_entrance"]=ui._segments({None:"关闭","下方":"下方","左侧":"左侧","右侧":"右侧","上方":"上方"},
        e.get("screen_entrance"),lambda v:ops.edit(ui,"screen_entrance",v,title="调整画外入场",refresh=True,merge=False))
    section_end(ui)


def screen(ui,target,tab):
    limits=binding(ui.doc.data,ui.item,ui.doc.position,"limits")
    if not limits:return
    if tab=="timing":_timing(ui,limits)
    else:_framing(ui,target,limits)
    ui.form.addSpacing(14)
    footer=row(gap=8)
    back=ui.inputs["screen_back"]=button("返回屏幕初始状态",lambda:open_page(ui),"chevronLeft","",13)
    back.setFixedSize(METRIC["tiltFooter"] if ink.language=="zh" else back.sizeHint().width(),28)
    back.setStyleSheet("font-size:12px;padding:0 4px;")
    footer.addWidget(back)
    footer.addStretch(1)
    delete=ui.inputs["delete_movement"]=tool("trash","删除该动画",lambda:ui.action.emit("delete"),28,14,ink.signal)
    footer.addWidget(delete)
    ui.form.addLayout(footer)
