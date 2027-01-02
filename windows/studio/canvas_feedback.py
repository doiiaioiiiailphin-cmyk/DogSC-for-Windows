"""Live preview of the original EditorCanvasDragFeedback and slider value rows."""
from __future__ import annotations

from math import floor
from PySide6.QtCore import QEvent, QObject
from ui_motion import Motion
from .canvas_ink import readout, snap_guides
from .theme import tr

# Only sliderRow(..., showsCanvasValue: true) belongs in this set.
FIELDS = {"摄像头大小","圆角程度","摄像头描边","摄像头阴影","水平","垂直","素材缩放",
          "画布边距","画面圆角","内容圆角","外描边","阴影强度","框体比例","顶栏高度",
          "框体外圆角","调平","放大比例","终点比例","进入时长","退出时长"}


def percent(n):
    return f"{floor(n*100+.5)}%"


def display(shape, action, item):
    from .movement_views import compact
    x,y = item.get("x",.5),item.get("y",.5)
    sized = action.startswith("corner") or action=="pinch"
    kind = shape.kind
    if kind=="sticker":
        if action=="rotate":
            angle = item.get("rotation",0.)
            snapped = any(abs(angle-a)<.001 for a in (-180,-90,0,90,180))
            text = tr("%.0f° · 已吸附") % angle if snapped else f"{angle:.1f}°"
            return "贴图旋转",text,y
        if sized:
            return "贴图大小","W "+percent(item["w"]),y
        title = "贴图位置"
    elif kind=="mask":
        if sized:
            return "区域大小",f"W {percent(item['w'])} · H {percent(item['h'])}",y
        title = "区域位置"
    elif kind=="zoom":
        if sized:
            return "放大比例",compact(item["scale"])+"×",y
        title = "缩放焦点"
    elif kind in ("tilt","base"):
        if action=="rotate":
            return "平面旋转",compact(item.get("roll",0),1)+"°",y
        if kind=="tilt" and action=="body":
            return "3D 倾斜",f"X {compact(item['pitch'],1)}° · Y {compact(item['yaw'],1)}°",y
        if sized:
            return "屏幕大小",compact(item.get("scale",1.))+"×",y
        title = "缩放锚点" if kind=="tilt" else "屏幕位置"
    else:
        return None
    return title,f"X {percent(x)} · Y {percent(y)}",y


class Feedback(QObject):
    def __init__(self,canvas):
        super().__init__(canvas)
        self.canvas = canvas
        self.value = self.owner = None
        self.opacity = Motion(canvas,"snappy",lambda _:canvas.update())

    def show_value(self,bar,title,text):
        if not bar.isSliderDown():
            return
        self.value = title,text,.5
        if self.owner is not bar:
            self.owner = bar
            self.opacity.play()
        self.canvas.update()

    def dismiss(self,bar):
        if self.owner is bar:
            self.owner = None
            self.opacity.play(0.)

    def eventFilter(self,obj,ev):
        if ev.type()==QEvent.Type.Hide:
            self.dismiss(obj)
        return False

    def paint(self,p,frame):
        c = self.canvas
        if c.skimming or c.playing:
            return
        drag = c.controls.gesture()
        if c.snap:
            guides = dict(c.snap)
            snap_guides(p,frame,(guides.get("x",-1.),guides.get("y",-1.)),
                        drag.projected_guides if drag else ())
        if drag and drag.editing:
            item = c.doc.lookup(drag.shape.id)
            if not item:
                return
            if drag.shape.kind=="base":
                item = c.doc.data["style"] | item["style"]
            result = display(drag.shape,drag.action,item)
            if result:
                readout(p,frame,*result)
        elif self.value and self.opacity.current>0 and not c.drag:
            p.save()
            p.setOpacity(min(1.,self.opacity.current))
            readout(p,frame,*self.value)
            p.restore()


def attach(inspector,title,bar,field):
    if title not in FIELDS or inspector.page=="group":
        return
    if title in ("进入时长","退出时长") and (inspector.item or {}).get("type")!="zoom":
        return
    monitor = getattr(inspector.window(),"monitor",None)
    if not monitor or not hasattr(monitor,"canvas"):
        return
    feedback = monitor.canvas.feedback
    def sync():
        feedback.show_value(bar,title,field.text())
    bar.installEventFilter(feedback)
    bar.sliderPressed.connect(sync)
    bar.parameterChanged.connect(sync)
    bar.sliderReleased.connect(lambda:feedback.dismiss(bar))
