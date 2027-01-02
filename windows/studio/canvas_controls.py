"""Direct manipulation of the projected screen, zoom, masks and stickers."""
from __future__ import annotations

from dataclasses import dataclass
from math import exp, hypot, isfinite

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QPainterPath, QPolygonF, QTransform

from engine import native_canvas as native
from engine.native_motion import geometry as tilt_geometry
from engine.stickers import is_sticker
from engine.ink import is_ink, edit_handles
from engine import video_layout
from engine.drawing import shaped
from ui_motion import Motion, continuous
from . import movement_edits
from .canvas_ink import CanvasInk, gap_marks
from .document import clamp, clip_at, finish
from .theme import tr


def point(values, offset=0):
    return QPointF(values[offset], values[offset+1])


def xy(item):
    return item.get("x",.5), item.get("y",.5)


def quad_path(points):
    path = QPainterPath()
    path.addPolygon(QPolygonF(points))
    path.closeSubpath()
    return path


def mask_args(frame, item):
    projection = frame[47:51] if frame[46] else frame[4:8]
    x,y = xy(item)
    w,h = item["w"],item["h"]
    return (*frame[4:16],*projection,*frame[20:24],x-w/2,y-h/2,w,h)


@dataclass
class Shape:
    kind: str
    id: str
    path: QPainterPath
    grips: tuple = ()
    axes: tuple = ()
    pivot: QPointF | None = None
    handle: QPointF | None = None
    puck: QPointF | None = None
    focus: tuple = ()
    frame: tuple = ()
    automatic: bool = False
    inserted: bool = False
    ink_pose: tuple = ()
    ink_handles: tuple = ()

    def hit(self, pos):
        def distance(pt):
            return hypot(pos.x()-pt.x(), pos.y()-pt.y())
        if self.puck is not None and distance(self.puck)<=19:
            return "puck"
        if self.handle is not None and distance(self.handle)<=(13 if self.kind=="sticker" else 16):
            return "rotate"
        if self.ink_handles:
            dist, idx = min((distance(pt), i) for i,(pt,_) in enumerate(self.ink_handles))
            if dist <= (11 if len(self.ink_handles)==8 else 12 if idx==2 else 13):
                return "ink"+str(idx)
        radius = 15 if self.kind=="mask" else 13
        hits = [(distance(p),i) for i,p in enumerate(self.grips)
                if max(abs(pos.x()-p.x()),abs(pos.y()-p.y()))<=radius]
        if hits:
            return "corner"+str(min(hits)[1])
        return "body" if self.path.contains(pos) else ""


@dataclass
class Gesture:
    shape: Shape
    action: str
    start: QPointF
    values: dict
    rect: QRectF
    title: str
    alignment: tuple = ()
    editing: bool = False
    time: float | None = None
    gaps: tuple = ()
    magnification: float = 0.
    anchor: native.MotionAnchor | None = None
    handle: QPointF | None = None
    projected_guides: tuple = ()


class CanvasControls:
    def __init__(self, canvas):
        self.canvas = canvas
        self.doc = canvas.doc
        self.ink = CanvasInk(canvas)
        self.screen = None
        self.hovered = (None,"")
        self.rollover = None
        self.rollover_opacity = Motion(canvas,"standard",lambda _:canvas.update())

    def available(self):
        c = self.canvas
        return not (c.playing or c.skimming or c.crop is not None or c.crop_view or
                    c.framing or c.property("screening"))

    def gesture(self):
        drag = self.canvas.drag
        return drag[1] if drag and drag[0]=="transform" else None

    def interaction_time(self):
        drag = self.gesture()
        if drag and drag.time is not None:
            return drag.time
        now = self.doc.position
        if (self.doc._gesture is None or self.canvas.drag is not None or
                getattr(self.canvas.parentWidget(), "scrubbing", False)):
            return now
        # EditorCanvasPreview.interactionPreviewTime also applies while editing
        # the inspector focus map. Preview the settled shot without seeking.
        item = self.selected()
        if item and item.get("type") in ("zoom", "tilt"):
            inspector = getattr(self.canvas.window(), "inspector", None)
            focus = getattr(inspector, "inputs", {}).get("focus_map")
            if (focus is not None and focus.item is item and
                    (focus.drag is not None or any(field.started for field in focus.readouts))):
                return native.interaction_time(self.doc.data, item, now)
        return now

    def selected(self):
        if not self.available():
            return None
        if not self.doc.selection and self.screen:
            clip = clip_at(self.doc.data, self.doc.position)
            return clip if clip and clip["id"]==self.screen else None
        if len(self.doc.selection)>1:
            selected = self.doc.selected()
            if all(e.get("type")=="subtitle" for e in selected):
                return next((e for e in selected if e["start"]<=self.doc.position<finish(e)),None)
            focus = self.doc.selection_focus(selected)
            if focus and self._group_overlay(focus):
                return focus
        if len(self.doc.selection)!=1:
            return None
        item = self.doc.lookup(self.doc.selection[0])
        if item and (item.get("type") in ("tilt","zoom","blur","spotlight","subtitle","motion","video") or is_sticker(item)
                     or item.get("type")=="key" and item.get("activity")
                     or item.get("inserted_image")):
            return item
        return None

    def shape(self, item=None):
        item = item or self.selected()
        if not item or item.get("hidden") or not item.get("enabled",True):
            return None
        c = self.canvas
        r = c.rect_for_frame()
        w,h,origin = r.width(),r.height(),r.topLeft()
        if min(w,h)<=0:
            return None
        ident = item["id"]
        kind = item.get("type","base")
        data = c.geometry_for_time()
        if is_sticker(item) or kind in ("blur","spotlight","subtitle","motion","video","key"):
            if not item["start"]<=self.doc.position<finish(item):
                return None
        if kind=="key" and item.get("activity"):
            box = data.get("overlays",{}).get(ident)
            if not box:
                return None
            rect = QRectF(*box).translated(origin)
            path = QPainterPath()
            radius = min(rect.width(),rect.height())/2
            path.addRoundedRect(rect,radius,radius)
            return Shape("key",ident,path)
        if kind=="subtitle":
            box = data.get("overlays",{}).get(ident)
            if not box:
                return None
            rect = QRectF(*box).translated(origin)
            return Shape(kind,ident,continuous(rect,6),pivot=rect.center())
        if kind in ("motion","video"):
            if kind=="video" and ident not in data.get("overlays",{}):
                return None
            x,y = xy(item)
            fraction = item.get("w",1. if kind=="motion" else .28)
            width = w*fraction
            center = QPointF(x*w,y*h)
            if kind=="motion":
                height = h*fraction
                rect = QRectF(0.,0.,width,height)
                rect.moveCenter(origin+center)
                path = continuous(rect,6)
            else:
                circular = item.get("shape")=="circle"
                height = width if circular else width*video_layout.aspect(item,w/h)
                rect = QRectF(0.,0.,width,height)
                rect.moveCenter(origin+center)
                radius = (min(width,height)*video_layout.corner(item,w/h)
                          if item.get("shape")=="rounded" else 0.)
                path = shaped(rect,radius,circular)
            g = native.geometry(5,w,h,0,0,*center.toTuple(),width,height,0.)
            grips = [point(g,i) for i in range(2,10,2)]
            if kind=="motion":
                grips = [QPointF(min(max(v.x(),7),max(w-7,7)),min(max(v.y(),7),max(h-7,7))) for v in grips]
            return Shape(kind,ident,path,tuple(v+origin for v in grips),pivot=center+origin)
        if is_sticker(item):
            spec = data.get("sticker_boxes",{}).get(ident)
            if not spec or min(spec[2:4])<=0:
                return None
            center = point(spec)+origin
            g = native.geometry(5,w,h,0,0,*spec)
            t = QTransform().translate(center.x(),center.y()).rotate(spec[4])
            path = t.map(continuous(QRectF(-spec[2]/2,-spec[3]/2,spec[2],spec[3]),6))
            shape = Shape("sticker",ident,path,tuple(point(g,i)+origin for i in range(2,10,2)),
                          pivot=center,handle=point(g)+origin)
            if is_ink(item):
                shape.ink_pose = center, spec[2]/(1920*item["w"])
                handles = edit_handles(item, (w,h), *shape.ink_pose)
                shape.ink_handles = tuple((QPointF(v["x"],v["y"]), v["title"]) for v in handles)
                if item["design"]["symbol"]=="ink.pointer":
                    shape.pivot = shape.ink_handles[1][0]
                    shape.grips = shape.grips[1:]
                elif handles:
                    shape.grips = ()
            return shape
        frame = data.get("canvas_frame")
        if not frame or not data.get("screen"):
            return None
        if kind in ("blur","spotlight"):
            if item.get("space")!="source":
                return None
            g = native.geometry(9,w,h,0,0,*mask_args(frame,item),-1,*frame[90:94],*frame[112:116])
            if g is None:
                return None
            corners = tuple(point(g,i)+origin for i in range(0,8,2))
            return Shape("mask",ident,quad_path(corners),corners,frame=frame)
        if kind=="zoom" and item.get("target")=="video":
            return None
        if kind not in ("base","zoom","tilt") and not item.get("inserted_image"):
            return None
        if kind not in ("zoom","tilt"):
            kind = "base"
        automatic = bool(item.get("automatic"))
        focus = tuple(frame[28:30]) if automatic else xy(item)
        clip = clip_at(self.doc.data, self.doc.position) or {}
        inserted = bool(clip.get("inserted_id") or clip.get("inserted_image") or clip.get("html_path"))
        g = native.screen(w,h,frame,focus,kind=="tilt" or inserted)
        if kind=="zoom":
            return Shape(kind,ident,QPainterPath(),puck=point(g,6)+origin,focus=focus,
                         frame=frame,automatic=automatic)
        corners = [point(frame,i)+origin for i in range(8,16,2)]
        indices = (8,12,16,20) if kind=="tilt" else (16,)
        return Shape(kind,ident,quad_path(corners),tuple(point(g,i)+origin for i in indices),
                     tuple(g[i+2:i+4] for i in indices),point(g)+origin,
                     point(g,2)+origin if kind=="tilt" else None,
                     point(g,4)+origin if kind=="tilt" else None,
                     frame[26:28],frame,automatic,inserted)

    @staticmethod
    def _group_overlay(item):
        return is_sticker(item) or item.get("type") in ("blur","spotlight","motion","video")

    def group_shapes(self,focus):
        """Match canvasObjectChrome group membership without duplicating the focus grips."""
        if len(self.doc.selection)<2 or not self.available():
            return
        for item in self.doc.selected():
            if (focus and item["id"]==focus.id) or not self._group_overlay(item):
                continue
            shape=self.shape(item)
            if shape is not None:
                yield shape

    def paint(self,p,r):
        s = self.shape()
        grouped=False
        if len(self.doc.selection)>1:
            p.save()
            p.setClipRect(r)
            for shape in self.group_shapes(s):
                self.ink.group_outline(p,shape,self.hovered[0]==shape.id)
                grouped=True
            p.restore()
        if s is None:
            return grouped
        hover = self.hovered[1] if self.hovered[0]==s.id else ""
        gesture = self.gesture()
        self.ink.paint(p,s,r,hover,gesture.action if gesture and gesture.editing else "")
        if gesture and gesture.gaps:
            gap_marks(p,r,gesture.gaps)
        return True

    def paint_rollover(self,p,r):
        if not self.rollover or not self.available() or self.canvas.drag:
            return
        shape,revision,time,rect = self.rollover
        if (self.doc.revision!=revision or self.doc.position!=time or r!=rect
                or shape.id in self.doc.selection or shape.id==self.screen):
            return
        self.ink.rollover(p,shape,r,self.rollover_opacity.current)

    def keyboard_hint(self,pos):
        # The semantic hint is a capsule. At a cut there may be two edits
        # of one continuous plate, so use the current piece's own rect.
        for item in self.canvas.visible_items():
            if item["type"]=="key" and item.get("activity") and not self.doc.locked(item):
                shape = self.shape(item)
                if shape and shape.path.contains(pos):
                    return item
        return None

    def _under_pointer(self,pos,selected):
        if pos is None or not self.available() or self.canvas.drag:
            return None
        c = self.canvas
        if not c.rect_for_frame().contains(pos):
            return None
        item = self.top_item(pos)
        if not item and (not selected or selected.kind not in ("tilt","base")) and c.within_screen(pos):
            item = clip_at(self.doc.data,self.doc.position)
        if not item or self.doc.locked(item):
            return None
        if item["id"] in self.doc.selection and (len(self.doc.selection)==1 or
                (selected and selected.id==item["id"]) or not self._group_overlay(item)):
            return None
        shape = self.shape(item)
        return shape if shape and shape.path.contains(pos) else None

    def candidates(self):
        # Collapsing or hiding a timeline row does not take it out of the composition.
        visible = [e for e in self.canvas.visible_items() if e["type"]!="zoom" and e.get("enabled",True)]
        video = any(item["type"]=="video" for item in visible)
        def layer(item):
            kind = item["type"]
            if kind=="subtitle":return float("inf")
            if kind=="key":return 40_000_000
            if item["id"] in self.doc.selection:
                if kind in ("blur","spotlight"):return 30_000_000
                if not video:
                    if kind=="motion" and not item.get("cameraSlot"):return 20_000.
                    if is_sticker(item):return 10_000.
            if kind in ("blur","spotlight"):return -10_000_000.
            return item.get("layer",0)*4+(2 if kind=="motion" else 0 if kind=="video" else 1)
        return sorted(reversed(visible),key=layer,reverse=True)

    def top_item(self,pos):
        return next((e for e in self.candidates() if self.canvas.hit_overlay(e,pos)),None)

    def _hit(self,pos):
        s = self.shape()
        if s is None or self.doc.locked(self.doc.lookup(s.id)):
            return None,""
        action = s.hit(pos)
        if action and s.kind in ("base","tilt") and (self.canvas.within_camera(pos) or self.top_item(pos)):
            return s,""
        if action=="body" and s.kind in ("video","motion","sticker"):
            other = self.top_item(pos)
            if other and other["id"]!=s.id:
                return s,""
        return s,action

    def hover(self,pos=None):
        s,action = self._hit(pos) if pos is not None else (None,"")
        c = self.canvas
        ambient = None if action else self._under_pointer(pos,s)
        state = (ambient.id,"over") if ambient else (s.id if s and action else None,action)
        if ambient:
            self.rollover = ambient,self.doc.revision,self.doc.position,c.rect_for_frame()
        if self.hovered != state:
            if ambient:
                self.rollover_opacity.name = "fade" if ambient.kind=="base" else "standard"
                if ambient.kind in ("mask","subtitle","key"):
                    self.rollover_opacity.play(1.,1.)
                else:
                    self.rollover_opacity.play(1.,0.)
            elif self.hovered[1]=="over":
                if self.rollover and self.rollover[0].kind in ("mask","subtitle","key"):
                    self.rollover_opacity.play(0.,0.)
                else:
                    self.rollover_opacity.play(0.)
        if state != self.hovered:
            self.hovered = state
            tip = ""
            if action.startswith("ink"):
                tip = s.ink_handles[int(action[3:])][1]
            if action=="rotate":
                tip = "拖动旋转贴图" if s.kind=="sticker" else "拖动旋转，双击恢复水平"
            if action=="puck":
                if s.kind=="tilt":
                    tip = "拖动调整构图并保留鼠标跟随，双击居中" if s.automatic else "拖动调整 3D 缩放锚点，双击居中"
                else:
                    tip = "自动跟随焦点 · 拖动切换手动定位，双击居中" if s.automatic else "拖动调整缩放焦点，双击居中"
            c.setToolTip(tr(tip) if tip else "")
            c.update()
        if ambient or (s and s.kind=="key"):
            c.unsetCursor()
            return True
        if not action:
            if s is not None:
                c.unsetCursor()
            return s is not None
        c.setCursor(Qt.CursorShape.CrossCursor if action.startswith(("corner","ink")) else
                    Qt.CursorShape.PointingHandCursor if action=="puck" else Qt.CursorShape.OpenHandCursor)
        return True

    def _alignment(self, item, rect):
        data = self.canvas.geometry_for_time().get("overlays",{})
        w,h = rect.width(),rect.height()
        def bounds(effect):
            if effect.get("type") in ("motion","video"):
                s = self.shape(effect)
                if s is not None:
                    return s.path.boundingRect().translated(-rect.topLeft()).getRect()
            return data.get(effect["id"])
        x,y,width,height = bounds(item)
        cx,cy = xy(item)
        peers = []
        for other in self.canvas.visible_items():
            key = other["id"]
            if (key==item["id"] or other.get("opacity",1.)<=.01 or
                    not (is_sticker(other) or other["type"] in ("motion","video"))):
                continue
            box = bounds(other)
            if not box:continue
            a,b,c,d = box
            peers.extend((a/w,b/h,c/w,d/h))
        return (cx,cy,width/w,height/h,(x+width*.5)/w-cx,(y+height*.5)/h-cy), peers

    def _target(self,clip):
        return (clip["style"] if len(self.doc.data["clips"])>1 or
                any(k in clip["style"] for k in ("x","y","scale")) else self.doc.data["style"])

    def press(self,pos,*,new_selection=False):
        s, action = self._hit(pos)
        if s and s.kind=="key":
            return False
        if s and new_selection and s.path.contains(pos):
            action = "body"
        if not action:
            return False
        item = self.doc.lookup(s.id)
        if s.kind=="base":
            values = self.doc.data["style"] | item["style"]
        else:
            values = item.copy()
        if action.startswith("ink"):
            title = "调整标注"
        elif action=="rotate":
            title = "旋转贴图" if s.kind=="sticker" else "调整屏幕平面旋转"
        elif action=="puck":
            title = "调整缩放焦点" if s.kind=="zoom" else "调整屏幕 3D 锚点"
        elif action=="body":
            title = {"base":"移动屏幕素材","tilt":"调整屏幕 3D 倾斜",
                     "sticker":"移动叠加内容","mask":"移动打码区域","subtitle":"移动字幕",
                     "video":"移动叠加内容","motion":"移动叠加内容"}[s.kind]
        else:
            title = {"base":"缩放屏幕素材","tilt":"调整屏幕 3D 大小",
                     "sticker":"调整贴图大小","mask":"调整打码大小",
                     "video":"调整视频大小","motion":"调整动效大小"}[s.kind]
        gesture = Gesture(s,action,QPointF(pos),values,self.canvas.rect_for_frame(),title)
        if action=="puck":
            box = gesture.rect
            clip = clip_at(self.doc.data, self.doc.position) or {}
            gesture.anchor = native.MotionAnchor(self.doc.data,s.id,self.doc.position,clip,
                                                  box.width(),box.height(),(s.puck-box.topLeft()).toTuple())
            if not gesture.anchor.ptr:
                return False
        if action=="body" and s.kind in ("sticker","video","motion"):
            gesture.alignment = self._alignment(item,gesture.rect)
        self.canvas.drag = ("transform",gesture)
        self.canvas._sync_tools()
        self.canvas.update()
        return True

    def _focus(self,item,x,y):
        if item["type"]=="tilt":
            movement_edits.update(self.doc,item,"focus",x,y)
        else:
            item.update(x=x,y=y,automatic=False)
            item.pop("follow_reference",None)

    def double(self,pos):
        s, action = self._hit(pos)
        if not action:
            return False
        if self.gesture():
            self.cancel()
        item = self.doc.lookup(s.id)
        if action=="rotate" and s.kind=="tilt":
            with self.doc.edit("重置平面旋转"):
                movement_edits.update(self.doc,item,"roll",0.)
        elif action=="puck":
            with self.doc.edit("居中缩放焦点" if s.kind=="zoom" else "居中屏幕 3D 锚点"):
                self._focus(item,.5,.5)
        else:
            return False
        self.canvas.changed.emit()
        self.canvas.update()
        return True

    def move(self,pos,alt=False):
        drag = self.gesture()
        if not drag:
            return False
        if drag.action=="pinch":
            return True
        item = self.doc.lookup(drag.shape.id)
        if not item or self.doc.locked(item) or not self.available():
            self.cancel()
            return True
        delta = pos-drag.start
        dx,dy = delta.x(),delta.y()
        s,action,values = drag.shape,drag.action,drag.values
        threshold = (3 if s.kind in ("sticker","video","motion","subtitle") and action=="body" else
                     2 if s.kind=="tilt" and action=="rotate" else
                     1 if action.startswith("ink") or action in ("body","puck") or s.kind in ("mask","video","motion") else 0)
        if not drag.editing:
            if hypot(dx,dy)<threshold or not (dx or dy):
                return True
            drag.editing = True
            self.doc.begin(drag.title)
            if s.kind in ("tilt","zoom"):
                drag.time = native.interaction_time(self.doc.data,item,self.doc.position)
            if not action.startswith(("corner","ink")):
                self.canvas.setCursor(Qt.CursorShape.ClosedHandCursor)
        c = self.canvas
        w,h = drag.rect.width(),drag.rect.height()
        root = drag.rect.topLeft()
        c.snap.clear()
        def calc(mode,*args):
            return native.geometry(mode,w,h,dx,dy,*args)
        def guides(coords):
            c.snap.extend((k,v) for k,v in zip("xy",coords) if v>=0)
        with self.doc.edit(drag.title):
            if s.kind=="subtitle":
                margin = calc(16,1.-values.get("y",.95))[0]
                for subtitle in self.doc.selected(editable=True):
                    if subtitle.get("type")=="subtitle":
                        subtitle["y"] = 1.-margin
            elif s.kind=="mask":
                idx = int(action[-1]) if action.startswith("corner") else -1
                result = calc(10,*mask_args(s.frame,values),idx,*s.frame[90:94],*s.frame[112:116],
                              *(drag.start-root).toTuple())
                x,y,a,b = result[:4]
                item.update(x=x+a/2,y=y+b/2,w=a,h=b)
                guides(result[4:6])
                drag.projected_guides = tuple(root+point(result,i) for i in range(6,16,2))
            elif action=="puck":
                result = drag.anchor.move(dx,dy)
                if result is None:
                    return True
                drag.handle = point(result,4)+root
                self._focus(item,*result[:2])
                guides(result[2:4])
            elif action.startswith("ink"):
                result = edit_handles(values, (w,h), *s.ink_pose, int(action[3:]), dx, dy)
                item.update(result["position"], w=result["width"], rotation=result["rotationDegrees"],
                            design=result["design"])
            elif action=="rotate":
                key = "roll" if s.kind=="tilt" else "rotation"
                angle = calc(1,*(s.pivot-root).toTuple(),*(s.handle-root).toTuple(),values.get(key,0))[0]
                if s.kind=="sticker":
                    item["rotation"] = angle
                else:
                    movement_edits.update(self.doc,item,"roll",angle)
            elif action.startswith("corner"):
                idx = int(action[-1])
                if s.kind in ("motion","video"):
                    width = calc(14 if s.kind=="video" else 15,*(s.pivot-root).toTuple(),
                                 *(drag.start-root).toTuple(),values.get("w",1. if s.kind=="motion" else .28))[0]
                    if s.kind=="video":
                        item.update(video_layout.geometry(values,w/h,width=width))
                    else:
                        item.update(w=width,h=width)
                elif s.kind=="sticker":
                    width = values.get("w",.28)
                    value = calc(6,*(s.pivot-root).toTuple(),*(s.grips[idx]-root).toTuple(),width)[0]
                    if "h" in values and not values.get("preserve_aspect",False):
                        item["h"] = values["h"]*value/max(.0001,width)
                    item["w"] = value
                else:
                    scale = calc(4,*s.axes[idx],min(s.frame[6:8]),values.get("scale",1.),
                                 s.kind=="base",s.inserted)[0]
                    if s.kind=="base":
                        self._target(item)["scale"] = scale
                    else:
                        movement_edits.update(self.doc,item,"scale",scale)
            elif s.kind=="tilt":
                result = tilt_geometry(values.get("pitch",0.),values.get("yaw",0.),dx,dy,tilt=True)
                movement_edits.update(self.doc,item,"tilt_angles",*result[:2])
            elif s.kind=="base":
                travel = [1. if abs(d)<1. else d for d in (w-s.frame[2],h-s.frame[3])]
                result = calc(8,*xy(values),*travel)
                self._target(item).update(x=result[0],y=result[1])
                guides(result[2:4])
            elif s.kind in ("sticker","video","motion"):
                box,peers = drag.alignment
                result = calc(11,*box,not alt,len(peers)//4,*peers)
                item.update(x=result[0],y=result[1])
                guides(result[2:4])
                drag.gaps = result
        c.update()
        return True

    def magnify(self,event):
        """Dispatch trackpad input using EditorCanvasPreview's accumulated magnification."""
        from PySide6.QtWidgets import QApplication
        c = self.canvas
        phase = event.gestureType()
        gestures = Qt.NativeGestureType
        drag = self.gesture()
        if c.drag and (not drag or drag.action!="pinch"):
            return False
        if phase==gestures.EndNativeGesture:
            if not drag:
                return False
            return self.release(drag.start)
        if phase not in (gestures.BeginNativeGesture,gestures.ZoomNativeGesture):
            return False
        r = c.rect_for_frame()
        if not self.available() or QApplication.activeModalWidget():
            if drag:self.cancel()
            return False
        if drag is None:
            if not r.contains(event.position()) or self.doc._gesture is not None:
                return False
            item = self.selected()
            if not item and not self.doc.selection:
                item = clip_at(self.doc.data,self.doc.position)
            if not item or self.doc.locked(item) or item.get("inserted_image"):
                return False
            shape = self.shape(item)
            if not shape or shape.kind not in ("zoom","tilt","base"):
                return False
            title = {"zoom":"调整缩放比例","tilt":"调整屏幕 3D 大小","base":"缩放屏幕素材"}[shape.kind]
            initial = self.doc.data["style"] | item["style"] if shape.kind=="base" else item.copy()
            drag = Gesture(shape,"pinch",event.position(),initial,r,title)
            if shape.kind!="base":
                drag.time = native.interaction_time(self.doc.data,item,self.doc.position)
            self.doc.begin(title)
            drag.editing = True
            c.drag = ("transform",drag)
            c._sync_tools()
        s = drag.shape
        item = self.doc.lookup(s.id)
        if (not item or self.doc.locked(item) or
                (s.kind!="base" and self.doc.selection!=[s.id]) or
                (s.kind=="base" and clip_at(self.doc.data,self.doc.position) is not item)):
            self.cancel()
            return False
        if phase==gestures.ZoomNativeGesture and isfinite(event.value()):
            drag.magnification += event.value()
            factor = exp(clamp(drag.magnification,-20,20))
            value = drag.values.get("scale",1.) * factor
            with self.doc.edit(drag.title):
                if s.kind=="base":
                    limits = (.25,4.) if s.inserted else (.7,2.2)
                    self._target(item)["scale"] = clamp(value,*limits)
                else:
                    movement_edits.update(self.doc,item,"scale",value)
            c.update()
        return True

    def cancel(self):
        drag = self.gesture()
        if not drag:
            return False
        self.canvas.drag = None
        self.canvas.snap.clear()
        if drag.editing:
            self.doc.commit(cancel=True)
        self.hover(None)
        self.canvas.unsetCursor()
        self.canvas._sync_tools()
        self.canvas.update()
        return True

    def release(self,pos,alt=False):
        drag = self.gesture()
        if not drag:
            return False
        if drag.start!=pos or drag.editing:
            self.move(pos,alt)
        if not self.gesture():
            return True
        self.canvas.drag = None
        self.canvas.snap.clear()
        if drag.editing:
            self.doc.commit()
            if drag.shape.kind=="base" and not self.doc.selection:
                self.canvas.panelRequested.emit("home")
            else:
                self.canvas.changed.emit()
        self.hover(pos)
        self.canvas._sync_tools()
        self.canvas.update()
        return True
