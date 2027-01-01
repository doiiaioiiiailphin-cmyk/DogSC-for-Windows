"""Adapters for the original EditorOpeningChoice and EditorOpeningStage."""
from __future__ import annotations
from time import monotonic

import cv2
import numpy as np
from PySide6.QtCore import Qt, QRectF, QTimer
from PySide6.QtGui import QColor,QImage,QPainter,QPen,QMatrix4x4,QTransform,QPalette
from PySide6.QtWidgets import QWidget,QAbstractButton,QLineEdit,QSizePolicy

from engine.drawing import painting, shaped, Shadow,blurred
from engine.media import image_as_array
from engine.opening import opening,opening_focus,short_title
from engine.native_opening import PRESETS,stage
from engine.sync import intervals
from ui_motion import plate,reduced,Motion
from .theme import tr,ink,label,tool,button,col,row,icon,line,glyph

NAMES=("聚光","三联","大字")
CENTER=Qt.AlignmentFlag.AlignCenter


class Choice(QAbstractButton):
    def __init__(self,index,active,choose):
        super().__init__()
        self.index=index
        self.setText(tr(NAMES[index]))
        self.setAccessibleName(tr("开场方式"))
        self.setAccessibleDescription(self.text())
        self.setFixedHeight(73)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Fixed)
        self.setCheckable(True)
        self.setChecked(active)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clicked.connect(lambda _:choose(PRESETS[index]))

    def paintEvent(self,event):
        w=self.width()
        active=self.isChecked()
        # Native EditorOpeningChoice is a plain button. Press feedback
        # affects the poster, label and selection border as one surface.
        opacity=.75 if self.isDown() and self.isEnabled() else 1.
        scale=2 if self.devicePixelRatioF()>1 else 1
        if w in (78,79,84,85,86,87,88,89,90,91,92,93,94,96,98,102,110,118,126,134,144):
            language="en" if ink.language=="en" else "zh"
            state="on" if active else "off"
            exact=plate(f"choice-{language}-{self.index}-{state}-{w}",ink.dark,scale)
            with painting(self) as p:
                p.setOpacity(opacity)
                p.drawImage(QRectF(0,0,w,73),exact)
            return
        width=max(74,min(w,105))
        poster=plate(f"opening-{self.index}-{width}",ink.dark,scale)
        with painting(self) as p:
            p.setOpacity(opacity)
            p.setPen(Qt.PenStyle.NoPen)
            if active:
                fill=QColor(ink.focus)
                fill.setAlphaF(.09)
                p.setBrush(fill)
                p.setPen(QPen(QColor(ink.focus),1.5))
                p.drawRoundedRect(QRectF(.75,.75,w-1.5,71.5),9.25,9.25)
            # ImageRenderer centres the 73 pt choice in an 84 pt capture.
            p.drawImage(QRectF(4,4,w-8,46),poster,
                        QRectF(4*scale,round(9.5*scale),(width-8)*scale,46*scale))
            font=p.font()
            font.setPixelSize(11)
            p.setFont(font)
            p.setPen(QColor(ink.focus if active else ink.title))
            p.drawText(QRectF(1,54,w-2,15),CENTER,self.text())


def _thumbnail(owner):
    clip=next(iter(owner.doc.data.get("clips") or ()),None)
    samples=getattr(owner.window(),"samples",None)
    if not clip or not samples or not clip.get("path"):return
    width=clip.get("source_width") or clip.get("width") or owner.doc.data["width"]
    height=clip.get("source_height") or clip.get("height") or owner.doc.data["height"]
    scale=min(448/max(1,width),244/max(1,height))
    return samples.get(clip["path"],clip.get("in",0.),max(1,round(width*scale)),max(1,round(height*scale)))


def roster(owner):
    project=owner.doc.data
    first=next(iter(project.get("clips") or ()),{})
    camera=bool(first.get("camera") and
                (first.get("style") or {}).get("camera_visible",owner.values.get("camera_visible",True)))
    sticker=any(item.get("type") in ("text","image","key") and
                item.get("start",0.)<=.0001<item.get("start",0.)+item.get("duration",0.)
                for item in project.get("effects",()))
    return camera,sticker


def _camera_thumbnail(owner):
    first=next(iter(owner.doc.data.get("clips") or ()),{})
    samples=getattr(owner.window(),"samples",None)
    if not samples or not first.get("camera"):return
    slot=next(intervals(first,"camera"),None)
    if not slot:return
    start,end,base,rate=slot
    time=base+min(.05,(end-start)/2)*rate
    from engine.inspection import _dimensions
    try:w,h=_dimensions(first["camera"])
    except (ValueError,OSError,RuntimeError,KeyError):return None
    scale=min(128/max(1,w),110/max(1,h))
    return samples.get(first["camera"],time,max(1,round(w*scale)),max(1,round(h*scale)))


class Stage(QWidget):
    def __init__(self,owner):
        super().__init__()
        self.owner=owner
        self.setFixedHeight(146)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Fixed)
        self.clock=QTimer(self)
        self.clock.setTimerType(Qt.TimerType.PreciseTimer)
        self.clock.timeout.connect(self._tick)
        self.settle=QTimer(self)
        self.settle.setSingleShot(True)
        self.settle.timeout.connect(self._start)
        self.shadow=Shadow()
        self.extra_shadows=(Shadow(),Shadow())
        self.camera=None
        self.elements=roster(owner)
        self.started=None
        self.source=None
        self.disabled=None
        self.poster=None
        self.monitor=getattr(owner.window(),"monitor",None)
        if self.monitor:self.monitor.playState.connect(self.restart)
        samples=getattr(owner.window(),"samples",None)
        if samples:samples.ready.connect(self._ready)
        self._ready()

    def _ready(self):
        if self.owner.stage not in (None,self):return
        if self.camera is None and self.elements[0]:
            picture=_camera_thumbnail(self.owner)
            if picture is not None and not picture.isNull():
                self.camera=picture
                self.update()
        if self.source is not None:return
        image=_thumbnail(self.owner)
        if image is None or image.isNull():return
        self.source=image.convertToFormat(QImage.Format.Format_RGB32)
        self.focus=opening_focus(self.owner.doc.data)
        self.disabled=self.source.copy()
        pixels=image_as_array(self.disabled)
        rgb=cv2.cvtColor(pixels,cv2.COLOR_BGRA2BGR)
        gray=cv2.cvtColor(cv2.cvtColor(rgb,cv2.COLOR_BGR2GRAY),cv2.COLOR_GRAY2BGR)
        pixels[:,:,:3]=cv2.addWeighted(rgb,.35,gray,.65,0.)
        self.restart()

    def showEvent(self,event):
        super().showEvent(event)
        self.restart()

    def hideEvent(self,event):
        self.settle.stop()
        self.clock.stop()
        self.started=None
        super().hideEvent(event)

    def _can_preview(self):
        return (self.isVisible() and not reduced() and self.source is not None and
                self.owner.values.get("opening","none")!="none" and
                not getattr(self.monitor,"playing",False) and not getattr(self.owner.doc,"_gesture",None))

    def restart(self,*args):
        self.started=None
        self.poster=None
        self.clock.stop()
        self.settle.stop()
        if self._can_preview():self.settle.start(130)
        self.update()

    def _start(self):
        if self._can_preview():
            self.started=monotonic()
            self.clock.start(16)
            self.update()

    def _tick(self):
        if not self._can_preview() or monotonic()-self.started>=min(2.4,self.owner.values["opening_duration"]):
            self.clock.stop()
            self.started=None
        self.update()

    def _editorial(self,p,values,w,h):
        length=values["opening_duration"]
        if self.poster is None or self.started is not None:
            t=.18*length if self.started is None else (monotonic()-self.started)/min(1.,2.4/max(.01,length))
            picture=self.source.copy()
            opening(picture,dict(values,opening_x=self.focus[0],opening_y=self.focus[1]),t,{})
            if self.started is None:self.poster=picture
        else:picture=self.poster
        scale=min(w/picture.width(),h/picture.height())
        pw,ph=picture.width()*scale,picture.height()*scale
        p.drawImage(QRectF((w-pw)/2,(h-ph)/2,pw,ph),picture)

    def _floating(self,p,enabled,w,h):
        picture=self.source if enabled else self.disabled
        aspect=picture.width()/picture.height() if picture else 16/9
        width=min(w*.66,h*.64*aspect)
        rect=QRectF((w-width)*.5,h*.54-width/aspect*.5,width,width/aspect)
        length=self.owner.values["opening_duration"]
        t=length if self.started is None else (monotonic()-self.started)/min(1.,2.4/max(.01,length))
        mods=stage(self.owner.values,t,*self.elements)
        def attach(index,bounds,shadow,strength,blur,radius,circle=False):
            angle,ax,ay,perspective,scale,x,y,alpha,soft=mods[9*index:9*index+9]
            center=bounds.center()
            matrix=QMatrix4x4()
            if angle:matrix.rotate(angle,ax,ay,0.)
            transform=QTransform.fromTranslate(-center.x(),-center.y())
            if angle:transform*=matrix.toTransform(max(bounds.width(),bounds.height())/perspective)
            transform*=QTransform.fromScale(scale,scale)
            transform*=QTransform.fromTranslate(center.x()+x,center.y()+y)
            p.save()
            p.setOpacity(alpha)
            shadow.draw(p,bounds,radius,strength,blur/22,transform,circle)
            p.setWorldTransform(transform)
            return soft
        blur=attach(0,rect,self.shadow,.28,22/3,6)
        path=shaped(rect,6)
        p.fillPath(path,QColor.fromRgbF(.96,.96,.96))
        p.save()
        p.setClipPath(path,Qt.ClipOperation.IntersectClip)
        if picture:p.drawImage(rect,blurred(picture,blur*picture.width()/width) if blur else picture)
        else:
            for j,length in enumerate((.7,.9,.5)):
                box=QRectF(rect.left()+12,rect.center().y()-11+j*9,(width-24)*length,4)
                p.fillPath(shaped(box,2),QColor(0,0,0,26))
        p.restore()
        p.restore()
        camera,stickers=self.elements
        if stickers:
            box=QRectF(w*.2+4-19,h*.24-15,38,30)
            attach(2,box,self.extra_shadows[1],.25,4,6)
            p.translate(box.center())
            p.rotate(-6)
            p.fillPath(shaped(QRectF(-19,-15,38,30),6),QColor(ink.action if enabled else ink.secondary))
            glyph(p,"sparkle",QRectF(-7,-7,14,14),"#ffffff")
            p.restore()
        if camera:
            box=QRectF(w*.8-21,h*.72-21,42,42)
            attach(1,box,self.extra_shadows[0],.3,5,21,True)
            path=shaped(box,21,True)
            p.fillPath(path,QColor(ink.raised))
            if self.camera:
                p.save()
                p.setClipPath(path,Qt.ClipOperation.IntersectClip)
                s=min(self.camera.width(),self.camera.height())
                p.drawImage(box,self.camera,QRectF((self.camera.width()-s)/2,(self.camera.height()-s)/2,s,s))
                p.restore()
            else:glyph(p,"person",box.adjusted(12,12,-12,-12),ink.secondary)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor("white"),2))
            p.drawEllipse(box.adjusted(1,1,-1,-1))
            p.restore()

    def paintEvent(self,event):
        values=self.owner.values
        enabled=values["opening"]!="none"
        w,h=self.width(),self.height()
        with painting(self) as p:
            path=shaped(QRectF(0,0,w,h),12)
            p.fillPath(path,QColor(ink.inset))
            p.setClipPath(path)
            if self.source is not None and values["opening"] in PRESETS:self._editorial(p,values,w,h)
            else:self._floating(p,enabled,w,h)
            p.setClipping(False)
            p.strokePath(shaped(QRectF(.5,.5,w-1,h-1),11.5),QPen(QColor(255,255,255,26) if ink.dark else QColor(0,0,0,20),1))
            if not enabled:
                font=p.font()
                font.setPixelSize(11)
                font.setWeight(font.Weight.DemiBold)
                p.setFont(font)
                text=tr("未启用")
                box=QRectF(10,h-30,18+p.fontMetrics().horizontalAdvance(text),20)
                p.fillPath(shaped(box,10),QColor(0,0,0,128))
                p.setPen(QColor("white"))
                p.drawText(box,CENTER,text)


def _commit(owner,title,refresh=False,merge=None,**changes):
    v=owner.values
    data=owner.doc.data["style"]
    count=len(changes.get("opening_elements",v["opening_elements"]))
    maximum=min(1.2,(changes.get("opening_duration",v["opening_duration"])-.18)/(count-1)) if count>1 else 1.2
    changes["opening_stagger"]=max(0.,min(changes.get("opening_stagger",v["opening_stagger"]),maximum))
    with owner.doc.edit(title,merge):
        data.update(changes)
        v.update(changes)
    if refresh:
        def rebuild():
            owner.refresh(True)
            if owner.page=="home" and "opening" in owner.inline_groups:
                QTimer.singleShot(0,owner,lambda:owner.reveal_group("opening"))
        QTimer.singleShot(0,owner,rebuild)
    else:
        if isinstance(owner.stage,Stage):owner.stage.restart()
        if "opening_timeline" in owner.inputs:
            from .opening_timing import sync
            sync(owner)
        owner.update_summary("opening",summary(v))


def summary(values):
    from .inspector import OPENINGS
    if values["opening"]=="none":return tr("未启用")
    name=tr(OPENINGS.get(values["opening"],values["opening"]))
    length=f'{values["opening_duration"]:.1f}'.removesuffix(".0")
    return tr("%@ · %@ 秒").replace("%@",name,1).replace("%@",length,1)


def _toggle(owner,on):
    v=owner.values
    key=v["opening_preset"] if on else v["opening"]
    changes={}
    if on and key not in PRESETS:
        key="spotlight"
        changes["opening_curve"]="smooth"
    _commit(owner,"启用全局开场" if on else "关闭全局开场",True,
            opening=key if on else "none",opening_preset=key,**changes)


def _gallery(owner,inline):
    from .inspector import OPENINGS
    active=owner.values["opening"]
    def choose(name):
        if active==name:
            owner.inputs["opening_"+name].setChecked(True)
            return
        _commit(owner,"更换开场方式",True,opening=name,opening_preset=name)
    content=col(gap=8)
    grid=row(gap=8)
    owner.opening_cards=[]
    for i,preset in enumerate(PRESETS):
        choice=Choice(i,preset==active,choose)
        grid.addWidget(choice,1)
        owner.inputs["opening_"+preset]=choice
        owner.opening_cards.append(choice)
    content.addLayout(grid)
    if active=="headline":
        field=QLineEdit(owner.values.get("opening_headline") or "")
        field.setAccessibleName(tr("开场标题"))
        field.setPlaceholderText(tr("写一句开场标题"))
        palette=field.palette()
        palette.setColor(QPalette.ColorRole.PlaceholderText,QColor(255,255,255,73) if ink.dark else QColor(0,0,0,69))
        field.setPalette(palette)
        field.setStyleSheet(f"font-size:13px;min-height:20px;max-height:20px;padding:0 8px;border-radius:6px;border:1px solid {ink.divider};background:{ink.raised};")
        field.setFixedHeight(22)
        content.addWidget(field)
        helper=label("标题留空时使用聚光效果","small")
        helper.setFixedHeight(14)
        helper.setVisible(not bool(field.text().strip()))
        content.addWidget(helper)
        owner.inputs["opening_headline"]=field
        def change(text):
            limited=short_title(text)
            if text!=limited:field.setText(limited)
            _commit(owner,"修改开场标题",merge="opening_headline",opening_headline=limited)
            if helper.isHidden()!=bool(limited.strip()):
                helper.setVisible(not bool(limited.strip()))
                owner.form.invalidate()
                owner.content.setMinimumHeight(owner.page_form.sizeHint().height())
                if inline:QTimer.singleShot(0,owner,lambda:owner.reveal_group("opening"))
        field.textEdited.connect(change)
    elif active not in PRESETS:
        note=label(OPENINGS[active],"small")
        note.setFixedHeight(14)
        content.addWidget(note)
    owner.form.addLayout(content)


def _preview(owner):
    def play():
        monitor=getattr(owner.window(),"monitor",None)
        if monitor:
            monitor.pause()
            monitor.seek(0.)
            monitor.play()
    control=tool("play","预览开场",play,28,14,ink.focus)
    control.setEnabled(bool(owner.doc.data.get("clips")))
    owner.inputs["preview_opening"]=control
    return control


def _duration(owner,short=True):
    def update(value):
        _commit(owner,"调整开场总时长",merge="opening_duration",opening_duration=value)
    owner.slider("总时长","opening_duration",.4,8,suffix="s",decimals=1,fn=update,
                 tail=_preview(owner) if short else None,tail_gap=8,caption="时长" if short else None)
    owner.inputs["opening_duration"].sliderReleased.connect(
        lambda:owner.stage.restart() if isinstance(owner.stage,Stage) else None)


def build(owner,inline):
    def switch():
        return owner.check("启用开场","opening",value=enabled,fn=lambda state:_toggle(owner,state))
    enabled=owner.values["opening"]!="none"
    form=owner.form
    if inline:
        form.setSpacing(6)
        group=row(gap=12)
        owner.form=col()
        switch()
        group.addLayout(owner.form,1)
        owner.form=form
        more=button("",lambda:owner._open_overview("opening",False))
        more.setAccessibleName(tr("调整开场"))
        more.setFixedHeight(28)
        more.setStyleSheet("background:transparent;border:none;padding:0;")
        more.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        face=row(more,(5,0,5,0),4)
        title=label("调整开场")
        title.setStyleSheet(f"font-size:12px;font-weight:500;color:{ink.focus};")
        arrow=label("")
        arrow.setPixmap(icon("chevron",11,ink.focus).pixmap(11,11))
        for part in (title,arrow):
            part.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            face.addWidget(part)
        more.setFixedWidth(max(73,title.sizeHint().width()+25))
        group.addWidget(more)
        owner.inputs["opening_detail"]=more
        form.addLayout(group)
        if enabled:
            _gallery(owner,True)
            _duration(owner)
        return
    owner.badge.setText(tr("全片"))
    owner.badge.setFixedWidth(max(40,owner.badge.fontMetrics().horizontalAdvance(owner.badge.text())+18))
    owner.badge.show()
    form.setContentsMargins(16,14,16,18)
    form.setSpacing(0)
    older=enabled and owner.values["opening"] not in PRESETS
    outer=form
    if older:
        outer.setContentsMargins(6,14,6,24)
        form=col(margin=(10,0,10,0),gap=0)
        outer.addLayout(form)
        owner.form=form
    owner.stage=Stage(owner)
    form.addWidget(owner.stage)
    form.addSpacing(8)
    switch()
    if enabled:
        form.addSpacing(8)
        heading=label("方式")
        heading.setStyleSheet("font-size:12px;font-weight:500;")
        heading.setFixedHeight(15)
        form.addWidget(heading)
        form.addSpacing(7)
        _gallery(owner,False)
        form.addSpacing(14)
        if owner.values["opening"] in PRESETS:_duration(owner)
        else:
            from .opening_timing import build as build_timing
            build_timing(owner,outer)
            form=owner.form
    form.addSpacing(9)
    form.addWidget(line())
    owner.form=outer
