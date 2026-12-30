"""Map direct manipulation back through the renderer's actual composition."""
from __future__ import annotations
from PySide6.QtCore import QRectF, QPointF, Qt
from PySide6.QtGui import QPainterPath, QPolygonF
from .document import clip_at, clamp


class Picking:
    def geometry_for_time(self):
        frame=self.rect_for_frame()
        w,h=max(1,round(frame.width())),max(1,round(frame.height()))
        selected = next(iter(self.doc.selection)) if len(self.doc.selection) == 1 else ""
        time = self.controls.interaction_time() if hasattr(self,"controls") else self.doc.position
        key=(self.doc.revision,time,w,h,self.playing,selected)
        if key!=getattr(self,"_geometry_key",None):
            from engine import frame_geometry
            try:
                project = self.doc.data if self.playing else self.doc.data | {"_paused_selection":selected}
                self._geometry=frame_geometry(project,time,w,h)
            except (OSError,ValueError,RuntimeError,KeyError):
                self._geometry={}
            self._geometry_key=key
        return self._geometry

    def area(self,name):
        spec=self.geometry_for_time().get(name)
        if not spec:
            return QRectF()
        return QRectF(*spec).translated(self.rect_for_frame().topLeft())

    def hit_overlay(self,item,pos):
        if item.get("type")=="key" and item.get("activity"):
            shape = self.controls.shape(item)
            return bool(shape and shape.path.contains(pos))
        if item.get("type") in ("blur","spotlight","image","video","motion","subtitle") or item.get("face"):
            shape = self.controls.shape(item)
            if shape:
                return shape.path.contains(pos)
        return self.bounds(item).contains(pos)

    def within_screen(self,point):
        rect=self.rect_for_frame()
        corners=self.geometry_for_time().get("screen_quad")
        if not corners:
            return False
        return QPolygonF([QPointF(x,y)+rect.topLeft() for x,y in corners]).containsPoint(
            point,Qt.FillRule.OddEvenFill)

    @property
    def camera_tools(self):
        if not hasattr(self,"_camera_tools"):
            from .canvas_camera import CameraTools
            self._camera_tools = CameraTools(self)
        return self._camera_tools

    def within_camera(self,point):
        return bool(self.camera_tools.hit(point)[1])

    def camera_paint(self,p,frame):
        return self.camera_tools.paint(p,frame)

    def camera_hover(self,point):
        return self.camera_tools.hover(point)

    def camera_press(self,point,double=False):
        return self.camera_tools.press(point,double)

    def camera_drag(self,point):
        self.camera_tools.move(point)

    def camera_release(self,point):
        self.camera_tools.release(point)

    def wheelEvent(self,ev):
        if self.camera_tools.wheel(ev):
            ev.accept()
        else:
            ev.ignore()
