"""DogSC ProjectLibrary/FolderArtwork.swift. Coordinates are in the original 181×144 space."""
import json
from functools import lru_cache
from math import cos, sin, pi, hypot, ceil
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QRadialGradient
from PySide6.QtSvg import QSvgRenderer
from .theme import font, glyph, ink

PALETTE = (
    ("#a59af9", "#b5aafb", "#7361df"), ("#7dbced", "#94cbf6", "#3283d4"),
    ("#ffcc78", "#ffcd85", "#e69940"), ("#7ed6c0", "#8cdcc7", "#2ea689"),
    ("#f7a2af", "#fcb2bf", "#d06181"), ("#b0bdcf", "#b7c4d6", "#73849f"),
    ("#c5df8e", "#cde59c", "#7f9f46"), ("#ffab72", "#ffb997", "#e77545"))
BADGES = ("film","pico","tiny","spark","sun","bolt","sound","off")
BADGE_NAMES = ("播放","星光","爱心","四角星","笑脸","闪电","音符","无角标")
COLORS = ("藤紫","湖蓝","杏黄","薄荷","珊瑚","雾灰","新叶","橘子")
GROUPS = ("全部","数码","创作","日常","出行","灵感")
CENTER = Qt.AlignmentFlag.AlignCenter
NO_PEN = Qt.PenStyle.NoPen
HAND = Qt.CursorShape.PointingHandCursor


def clock(seconds):
    t = int(max(0, seconds))
    return (f"{t//3600}:" if t >= 3600 else "") + f"{t//60%60:02}:{t%60:02}"


def fill_image(p, image, rect, radius=0, *, fit=False):
    if image is None or image.isNull() or rect.isEmpty():
        return
    scale = (min if fit else max)(rect.width()/image.width(), rect.height()/image.height())
    bounds = QRectF(0, 0, image.width()*scale, image.height()*scale)
    bounds.moveCenter(rect.center())
    clip = QPainterPath()
    clip.addRoundedRect(rect, radius, radius)
    p.save()
    p.setClipPath(clip, Qt.ClipOperation.IntersectClip)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    p.drawImage(bounds, image)
    p.restore()


def block(p, rect, color, radius=0, border=None, width=1):
    p.setPen(QPen(QColor(border),width) if border else NO_PEN)
    p.setBrush(QColor(color) if isinstance(color, str) else color)
    p.drawRoundedRect(rect,radius,radius)


def selection_wash(strength=1.):
    # SwiftUI selectionWash is an accent overlay on the *current* surface.
    color = QColor(ink.action)
    color.setAlpha(int(255 * .1 * strength))
    return color


def divider(raised=False):
    if raised:
        return "#484849" if ink.dark else "#d5d6d8"
    return "#3c3d3d" if ink.dark else "#d3d4d5"


def text(p, rect, value, size, color, bold=False, align=Qt.AlignmentFlag.AlignLeft, mono=False, *, medium=False):
    pixels=ceil(size)
    face_font=font(pixels, bold, mono)
    if not bold and (medium or size==13):
        face_font.setWeight(QFont.Weight.Medium)
    if pixels!=size:
        face_font.setStretch(round(size*100/pixels))
    p.setFont(face_font)
    p.setPen(QColor(color))
    label = p.fontMetrics().elidedText(str(value), Qt.TextElideMode.ElideMiddle, max(0,int(rect.width())))
    p.drawText(rect, align | Qt.AlignmentFlag.AlignVCenter, label)


def face():
    def pt(x,y):
        return QPointF((x-.5)*181, (y-.5)*104)
    path = QPainterPath(pt(.005,.116))
    path.cubicTo(pt(.005,.052),pt(.034,.006),pt(.075,.006))
    path.lineTo(pt(.296,.006))
    path.cubicTo(pt(.326,.006),pt(.338,.012),pt(.36,.036))
    path.lineTo(pt(.433,.111))
    path.quadTo(pt(.46,.14),pt(.494,.14))
    path.lineTo(pt(.927,.14))
    path.quadTo(pt(.995,.14),pt(.995,.253))
    path.lineTo(pt(.982,.852))
    path.quadTo(pt(.98,.986),pt(.902,.986))
    path.lineTo(pt(.094,.986))
    path.quadTo(pt(.02,.986),pt(.017,.852))
    path.closeSubpath()
    return path


class Artwork:
    def __init__(self, index):
        self.base = index.host.resources / "Support/FolderArt"
        self.index = index
        self.motifs = {m["id"]:m for m in json.loads((self.base/"motifs.json").read_bytes())}
        self.face = face()

    @lru_cache(maxsize=6)
    def sheet(self, name):
        return QImage(str(self.base / "Stickers" / (name + ".webp")))

    @lru_cache(maxsize=120)
    def subject(self, key):
        item = self.motifs.get(key, self.motifs["dog"])
        src = self.sheet(item.get("atlas") or item["id"])
        if len(item["rect"]) == 4:
            return src.copy(*item["rect"])
        return src.scaled(380,380, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)

    @lru_cache(maxsize=60)
    def rim(self, key):
        image = self.subject(key)
        edge = QImage(264,264,QImage.Format.Format_ARGB32_Premultiplied)
        edge.fill(Qt.GlobalColor.transparent)
        with QPainter(edge) as p:
            rect = QRectF(12,12,240,240)
            fill_image(p, image, rect, fit=True)
            for n in range(24):
                a = n*pi/12
                fill_image(p, image, rect.translated(9*cos(a),9*sin(a)), fit=True)
            p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
            p.fillRect(edge.rect(),Qt.GlobalColor.white)
        return edge

    @lru_cache(maxsize=8)
    def badge(self, key):
        image = QImage(128,128,QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(Qt.GlobalColor.transparent)
        if key in BADGES[:-1]:
            svg = QSvgRenderer(str(self.base / "Marks" / f"badge-{key}.svg"))
            svg.setAspectRatioMode(Qt.AspectRatioMode.KeepAspectRatio)
            with QPainter(image) as p:
                svg.render(p)
        return image

    @lru_cache(maxsize=20)
    def photo(self, id):
        return QImage(str(self.index.photo_path(id)))

    @lru_cache(maxsize=192)
    def _thumbnail(self, kind, key, side):
        image = {"badge":self.badge, "rim":self.rim, "subject":self.subject}[kind](key)
        if side>=max(image.width(),image.height()):
            return image
        return image.scaled(side,side,Qt.AspectRatioMode.KeepAspectRatio,Qt.TransformationMode.SmoothTransformation)

    def paint_mark(self, p, kind, key, rect):
        transform=p.deviceTransform()
        side=max(1,ceil(rect.width()*hypot(transform.m11(),transform.m12())))
        # Sample the atlas once for full-size stickers. Pre-shrinking it
        # before rotating the cover softens the fine detail a second time.
        image=self.subject(key) if kind=="subject" and side>=37 else self._thumbnail(kind,key,side)
        fill_image(p,image,rect,fit=True)

    @lru_cache(maxsize=48)
    def _shadow(self, kind, key, radius, opacity):
        # Cache the blurred silhouette in FolderArtwork's local space. A hover
        # only changes the paper transforms, never the mask or its blur.
        import cv2
        import numpy as np
        scale=3
        shapes={"front":(181,104,0),"cover":(93,84,9),"note":(77,91,7),
                "rim":(80,80,0),"subject":(73,73,0),"photo":(66,66,13),
                "framed":(69,69,14.5),"badge":(21,21,0)}
        w,h,r=shapes[kind]
        rect=QRectF(-w/2,-h/2,w,h)
        pad=ceil(3*radius)+1
        bounds=rect.adjusted(-pad,-pad,pad,pad)
        im=QImage(int(bounds.width()*scale),int(bounds.height()*scale),QImage.Format.Format_ARGB32_Premultiplied)
        im.fill(Qt.GlobalColor.transparent)
        with QPainter(im) as q:
            q.setRenderHint(QPainter.RenderHint.Antialiasing)
            q.scale(scale,scale)
            q.translate(-bounds.topLeft())
            if kind=="front":
                q.fillPath(self.face,Qt.GlobalColor.black)
                q.strokePath(self.face,QPen(Qt.GlobalColor.black,1.2))
            elif key:
                self.paint_mark(q,kind,key,rect)
            else:
                block(q,rect,"black",r)
        pixels=np.frombuffer(im.bits(),np.uint8).reshape(im.height(),im.width(),4)
        alpha=cv2.GaussianBlur(pixels[:,:,3],(0,0),radius*scale,borderType=cv2.BORDER_CONSTANT)
        pixels[:,:,:3]=0
        pixels[:,:,3]=np.rint(alpha*opacity).astype(np.uint8)
        return bounds,im

    def shadow(self,p,kind,radius,opacity,dy=0,key=None):
        bounds,image=self._shadow(kind,key,radius,opacity)
        p.drawImage(bounds.translated(0,dy),image)

    def draw(self,p,center,width,f,up=0.,sample=None,draft=None):
        p.save()
        p.setRenderHints(QPainter.RenderHint.Antialiasing|QPainter.RenderHint.SmoothPixmapTransform)
        p.translate(center)
        p.scale(width/181,width/181)
        main,lip,deep = PALETTE[f["tint"]]
        for x,y,w,h,r in ((-15.5,-55,97,50,14),(-84.5,-43,169,98,15)):
            gradient=QLinearGradient(x,y,x+w,y+h)
            gradient.setColorAt(0,QColor(main))
            gradient.setColorAt(1,QColor(deep))
            block(p,QRectF(x,y,w,h),gradient,r)
        if sample:
            image,title,mark = sample
            p.save()
            p.translate(-12,-22-11*up)
            p.rotate(-4-4*up)
            self.shadow(p,"cover",2,.18)
            block(p,QRectF(-46.5,-42,93,84),"white",9)
            if image is not None:
                fill_image(p,image,QRectF(-42.5,-38,85,76))
            else:
                tint=QColor(deep)
                tint.setAlphaF(.7)
                p.fillRect(QRectF(-42.5,-38,85,76),tint)
                glyph(p,"opening",QRectF(-10,-10,20,20),"white")
            p.restore()
            p.save()
            p.translate(39,-9-12*up)
            p.rotate(12+6*up)
            self.shadow(p,"note",2,.17)
            block(p,QRectF(-38.5,-45.5,77,91),"white",7)
            block(p,QRectF(-31,-38,19,2),main,1)
            text(p,QRectF(-31,-32,63,12),mark[1] if mark else title,9,"#404040",True)
            if mark:
                text(p,QRectF(-31,-17,63,10),clock(mark[0]),7,"#404040",mono=True)
            p.restore()
        p.translate(0,19)
        path = self.face
        self.shadow(p,"front",3,.16,3)
        photo = draft
        if photo is None and f.get("photograph"):
            photo = self.photo(f["photograph"])
        if photo is not None and not photo.isNull() and f["fillsCover"]:
            p.save()
            p.setClipPath(path,Qt.ClipOperation.IntersectClip)
            fill_image(p,photo,QRectF(-90.5,-52,181,104))
            p.restore()
        else:
            gradient=QLinearGradient(0,-52,0,52)
            for pos,c in ((0,lip),(.93,main),(.98,"#ccffffff"),(1,main)):
                gradient.setColorAt(pos,QColor(c))
            p.fillPath(path,gradient)
            glow=QRadialGradient(-54.3,-83.2,125)
            glow.setColorAt(0,QColor(255,255,255,186))
            glow.setColorAt(1,QColor(255,255,255,0))
            p.fillPath(path,glow)
            p.save()
            # The 181 pt face and 73 pt sticker have odd widths. SwiftUI
            # rounds the nested offsets to the next whole point at 1x.
            p.translate(.5 if photo is None else 0,6)
            p.rotate(-6)
            if photo is not None and not photo.isNull():
                rect=QRectF(-33,-33,66,66)
                self.shadow(p,"framed" if f["whiteEdge"] else "photo",1.5,.18,2)
                fill_image(p,photo,rect,13)
                if f["whiteEdge"]:
                    block(p,rect,"transparent",13,"white",3)
            else:
                key = f["sticker"]
                framed=f["whiteEdge"] and width >= 70
                self.shadow(p,"rim" if framed else "subject",1.5,.18,2,key)
                if framed:
                    self.paint_mark(p,"rim",key,QRectF(-40,-40,80,80))
                self.paint_mark(p,"subject",key,QRectF(-36,-36,73,73))
            p.restore()
            badge=f["badge"]
            if width >= 70 and badge in BADGES[:-1]:
                p.save()
                p.translate(42,19 if badge=="film" else -15)
                p.rotate(-6)
                self.paint_mark(p,"badge",badge,QRectF(-16,-16,32,32))
                p.restore()
        p.strokePath(path,QPen(QColor(255,255,255,204),1.2))
        p.restore()
