"""Original EditorVideoClipInspector, including video-only framing and layer order."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt,QSignalBlocker,QTimer
from PySide6.QtWidgets import QLabel

from engine.video_layout import aspect,corner,framing_axes,geometry,mode
from engine.style import resolved_style
from .camera_inspector import _row_button
from .document import clip_at,finish
from .mask_framing import FramingPad
from .overlay_controls import section,setup
from .overlays import pair,position
from .sticker_creation import layer_for
from .theme import ink,label,row,tool,tr


ORDER_KEY="editor.video.last-camera-above"
SHAPES={"rectangle":"矩形","rounded":"圆角矩形","circle":"圆形"}


def placement(doc,settings,at,length,info):
    """EditorPostProductionInspectors.insertVideoOverlay fits the longest dimension."""
    start=min(max(0.,at),max(0.,doc.duration-.25))
    length=min(length,doc.duration-start)
    if length<=0:
        raise ValueError(tr("成片剩余时长不足以容纳这个速度下的完整片段。"))
    ratio=doc.data["width"]/doc.data["height"]
    source=info["height"]/max(1,info["width"])
    width=min(1.,1/(max(.001,source)*ratio))
    above=settings is None or settings.value(ORDER_KEY,True,type=bool)
    values=dict(x=.5,y=.5,opacity=1.,volume=1.,muted=False,focus_x=.5,focus_y=.5,content_scale=1.,
                video_aspect=source,camera_mode="inset" if above else "behind",layer=layer_for(doc,start,length))
    values.update(geometry(values,ratio,width=width))
    return start,length,values


def _filename(ui,item):
    header=ui.title.parentWidget()
    if not hasattr(ui,"video_filename"):
        ui.video_filename=QLabel(header)
        ui.video_filename.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    header.setFixedHeight(67)
    ui.header_layout.setContentsMargins(10,1,11,18)
    from .timeline_transfer import source_title
    # EditorInspectorView.inspectorHeader uses the full file name for a video
    # asset, independently of its media-bin label or the selected trim.
    name=(source_title(ui.doc.data,item) if item.get("recording_id") or not item.get("path")
          else Path(item["path"]).name)
    caption=ui.video_filename
    caption.setStyleSheet(f"color:{ink.secondary};font-size:12px;")
    width=max(140,ui.content.width()-32)
    caption.setGeometry(16,41,width,15)
    caption.setTextFormat(Qt.TextFormat.PlainText)
    caption.setText(caption.fontMetrics().elidedText(name,Qt.TextElideMode.ElideMiddle,width))
    caption.setToolTip(name)
    caption.show()
    caption.raise_()


def _framing(ui,item,ratio,on_scale):
    source=1./aspect(item,ratio)
    radius={"circle":.5,"rounded":corner(item,ratio)}.get(item.get("shape"),0.)
    focus=("focus_x","focus_y")
    keys=(*focus,"content_scale")

    def update_reset():
        reset.setEnabled(any(abs(item.get(k,d)-d)>1e-6 for k,d in zip(keys,(.5,.5,1.))))

    def change(x=None,y=None,z=None):
        with ui.doc.edit("调整蒙版内取景",("framing",item["id"])):
            for key,value in zip(keys,(x,y,z)):
                if value is not None:
                    item[key]=value
        for k in focus:
            edit=ui.inputs[k]
            with QSignalBlocker(edit):
                edit.setValue(item.get(k,.5)*100)
        if z is not None:
            slider=ui.inputs["content_scale"]
            slider.setValue(round(z*100))
        update_reset()
        pad.update()

    def axis(key,value):
        change(value if key=="focus_x" else None,value if key=="focus_y" else None)

    # The original pad passes previewImage:nil for a VideoClip. Its placeholder
    # is deliberately independent of playback time and the selected file.
    pad=FramingPad(ui,item,source,source,radius,False,change,keys,(1.,4.))
    ui.inputs["video_framing_pad"]=pad
    ui.form.addWidget(pad)
    # Swift's pad contains its own 9pt internal gap. The surrounding
    # inspector form already contributes 8pt between consecutive rows.
    ui.form.addSpacing(1)
    layout=row(gap=8)
    layout.addWidget(pair(ui,*[(k,name,"蒙版取景 "+name,item.get(k,.5),0.,100.,100.,"%",0)
                               for k,name in zip(focus,("X","Y"))],axis),1)
    reset=tool("scope","重置蒙版内取景",lambda:change(.5,.5,1.),32,18)
    reset.setFixedHeight(30)
    layout.addWidget(reset)
    ui.inputs["video_framing_reset"]=reset
    ui.form.addLayout(layout)
    update_reset()
    on_scale.extend((update_reset,pad.update))


def _camera_order(ui,item,ratio):
    time=ui.doc.position
    if not item["start"]<=time<finish(item):
        time=item["start"]
    clip=clip_at(ui.doc.data,time)
    if not clip or clip.get("inserted_id") or not (clip.get("camera") or clip.get("camera_only")):
        return
    style=resolved_style(ui.doc.data,clip)
    primary=bool(clip.get("camera_only") and style["camera_fullscreen"])
    which=mode(item,primary,ratio)
    above=which=="inset" or which=="original" and not primary

    def change(value):
        with ui.doc.edit("调整叠放顺序"):
            item["camera_mode"]=value
            item.pop("legacy_minimum_aspect",None)
        if ui.settings is not None:
            ui.settings.setValue(ORDER_KEY,value=="inset")

    section(ui,"叠放顺序","layers")
    ui.inputs["camera_mode"]=ui._segments({"behind":"视频在上","inset":"摄像头在上"},
                                           "inset" if above else "behind",change)


def video_controls(ui):
    item=ui.item
    setup(ui,"叠加视频",16)
    _filename(ui,item)
    ratio=ui.doc.data["width"]/ui.doc.data["height"]
    shape=item.get("shape","rectangle")
    axes=framing_axes(item,ratio)
    on_scale=[]

    def refresh():
        if ui.item is item:
            ui.refresh(True)

    def update(reason,refresh_now=False,**geometry_values):
        with ui.doc.edit(reason,("video",item["id"],reason)):
            if reason=="铺满画布":
                item.update(x=.5,y=.5)
            elif reason=="调整视频位置":
                item.update(x=.78,y=.76)
            item.update(geometry(item,ratio,**geometry_values))
        if refresh_now:
            QTimer.singleShot(0,ui,refresh)
        elif "radius" in geometry_values:
            pad=ui.inputs.get("video_framing_pad")
            if pad:
                pad.radius=geometry_values["radius"]
                pad.update()

    def fill():
        update("铺满画布",True,width=max(1.,1/(aspect(item,ratio)*ratio)),shape="rectangle")

    def scale(value):
        ui._write("content_scale",value)
        for callback in on_scale:
            callback()
        if axes!=framing_axes(item,ratio) and not ui.inputs["content_scale"].isSliderDown():
            QTimer.singleShot(0,ui,refresh)

    section(ui,"布局","layout")
    actions=row(gap=8)
    for key,title,fn in (("video_fill","铺满画布",fill),
                         ("video_shrink","缩为小窗",lambda:update("调整视频位置",True,width=.32))):
        button=_row_button(title,fn)
        actions.addWidget(button,1)
        ui.inputs[key]=button
    ui.form.addLayout(actions)
    position(ui,"画布位置")
    ui.slider("大小","w",10,150,1.,"%",100,fn=lambda width:update("大小",width=width))

    section(ui,"蒙版","shape")
    ui.inputs["shape"]=ui._segments(SHAPES,shape,lambda s:update("调整视频蒙版",True,shape=s))
    if shape=="rounded":
        ui.slider("圆角程度","mask_radius",0,50,.12,"%",100,value=corner(item,ratio),
                  fn=lambda r:update("圆角程度",radius=r))
    ui.slider("取景缩放","content_scale",1.,4.,1.,"×",1.,2,fn=scale)
    fields=ui.form.itemAt(ui.form.count()-1).layout()
    edit=fields.itemAt(fields.count()-1).widget()
    def fit_scale():
        width=52 if len(edit.text())>4 else 44
        edit.setFixedWidth(width)
        fields.itemAt(fields.count()-2).spacerItem().changeSize(52-width,0)
        fields.invalidate()
    edit.valueChanged.connect(fit_scale)
    ui.inputs["content_scale"].valueChanged.connect(fit_scale)
    fit_scale()
    ui.inputs["content_scale"].sliderReleased.connect(
        lambda:QTimer.singleShot(0,ui,refresh) if axes!=framing_axes(item,ratio) else None)
    if axes==(True,True):
        _framing(ui,item,ratio,on_scale)
    elif axes[0]:
        ui.slider("水平取景","focus_x",0,100,.5,"%",100)
    elif axes[1]:
        ui.slider("垂直取景","focus_y",0,100,.5,"%",100)

    _camera_order(ui,item,ratio)
    section(ui,"外观","halfCircle")
    ui.slider("不透明度","opacity",0,100,1.,"%",100)
    if item.get("audio_group"):
        ui.form.addWidget(label("声音已分离到音频轨","muted"))
    else:
        ui.slider("音量","volume",0,100,1.,"%",100)
    ui.inputs["video_delete"]=ui.remove_button("删除视频")

