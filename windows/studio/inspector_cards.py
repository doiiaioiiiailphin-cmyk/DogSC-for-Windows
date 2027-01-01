"""Editable Inspector controls, native thumbnail plates and live project preview."""
from __future__ import annotations
from functools import lru_cache
from pathlib import Path
from zipfile import ZipFile
import json
from PySide6.QtCore import Qt,QRectF,QRect,QSize,QTimer
from PySide6.QtGui import QColor,QPainter,QPainterPath,QPen,QImage,QIcon,QPixmap,QFontMetrics
from PySide6.QtWidgets import QWidget,QAbstractButton,QButtonGroup,QSizePolicy
from engine.geometry import Layout
from engine.drawing import shaped,decoration,Shadow
from .theme import button,label,row,panel,tr,ink,font,icon,glyph
from .document import clamp

NATIVE=Path(__file__).with_name('inspector_assets.zip')
CENTER=Qt.AlignmentFlag.AlignCenter
FAMILIES=(("none","无边框"),("mac","Windows 窗口"),("browser","Windows 浏览器"),("phone","iPhone"),("tablet","iPad"))
NAMES=dict(none='none',mac='windowLight',macDark='windowDark',browser='browserLight',
           browserDark='browserDark',phone='devicePhone',tablet='deviceTablet')
# Preserve the saved frame identifiers and ScreenFrameDefaults.swift proportions.
PRESETS={"none":(1.,24.,24.,.28),"mac":(.96,22.,0.,.24),"macDark":(.96,22.,0.,.32),
         "browser":(1.08,22.,0.,.22),"browserDark":(1.08,22.,0.,.30),
         "phone":(1.,64.,40.,.24),"tablet":(1.,48.,24.,.24)}
def frame_choice(key):
    if key.startswith("device"):key="phone" if "Phone" in key else "tablet"
    if key.startswith("window"):key="macDark" if key.endswith("Dark") else "mac"
    if key=="browserLight":key="browser"
    return key if key in PRESETS else "none"

def frame_defaults(key):
    toolbar,outer,inner,shadow=PRESETS[frame_choice(key)]
    return dict(frame=key,frame_scale=1.,toolbar_scale=toolbar,frame_outer=outer,frame_inner=inner,
                radius=inner,border=0.,border_color='#FFFFFF',border_opacity=1.,shadow=shadow)

def segments(options,selected,changed,owner=None):
    from .segmented import Segments
    return Segments(options,selected,changed,owner)

@lru_cache(maxsize=1)
def archive():
    bundle=ZipFile(NATIVE)
    return bundle,json.loads(bundle.read("index.json"))["files"]

def inspector_asset(name):
    bundle,index=archive()
    return bundle.read(index[name])

@lru_cache(maxsize=220)
def plate(name):
    return QImage.fromData(inspector_asset(name),"PNG")

def native(name,ratio):
    scheme='dark' if ink.dark else 'light'
    return plate(f'{name}-{scheme}-{2 if ratio>1 else 1}x.png')

def covered(p,rect,img):
    if img is None or img.isNull() or rect.isEmpty():return
    s=max(rect.width()/img.width(),rect.height()/img.height())
    w,h=rect.width()/s,rect.height()/s
    p.drawImage(rect,img,QRectF((img.width()-w)/2,(img.height()-h)/2,w,h))

def source_image(owner,width=640):
    c=owner.item or {}
    samples=getattr(owner.window(),'samples',None)
    if not samples or not c.get('path'):return
    start=c.get('in',0)
    value=max(0,owner.doc.position-c.get('start',0))
    clock=start+value*c.get('speed',1)
    size=(c.get('source_width') or c.get('width'),c.get('source_height') or c.get('height'))
    if not all(size):size=owner.doc.data['width'],owner.doc.data['height']
    ratio=clamp(size[0]/max(1.,size[1]),.1,10.)
    if ratio>=1:w,h=width,round(width/ratio)
    else:w,h=round(width*ratio),width
    return samples.get(c['path'],round(clock,2),w,h)

def observe(widget,owner):
    samples=getattr(owner.window(),'samples',None)
    if samples:samples.ready.connect(widget.update)

def pattern(p,rect,index,ratio,miniature=False):
    # The thumbnail is a distinct upstream SwiftUI view from the export background.
    group='grid' if index<5 else 'dynamic'
    key=index if index<5 else index-5
    side=min((85,90,110),key=lambda n:abs(n-rect.width()))
    img=native(f'{group}-{key}-{side}',ratio)
    if img.isNull():return
    if miniature:p.drawImage(rect,img)
    else:
        p.save()
        p.setClipRect(rect,Qt.ClipOperation.IntersectClip)
        if group=='dynamic':
            p.drawImage(rect,img)
        else:
            # Tile in logical units as PatternMiniatureView does.
            freq=(12,12,10,10,14)[index]
            cycle=side//freq*freq
            if index==4:cycle=side//(freq*2)*(freq*2)
            src=QRectF(0,0,cycle*img.width()/side,cycle*img.height()/side)
            for x in range(0,round(rect.width()),cycle):
                for y in range(0,round(rect.height()),cycle):
                    p.drawImage(QRectF(rect.left()+x,rect.top()+y,cycle,cycle),img,src)
        p.restore()

class FramePreview(QWidget):
    def __init__(self,owner,presets):
        super().__init__()
        self.owner=owner
        self.presets=tuple(presets)
        self.setFixedHeight(146)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Fixed)
        self.shadow=Shadow()
        observe(self,owner)
        source_image(owner)

    def paintEvent(self,event):
        owner=self.owner
        style=owner.values
        if "background" not in style:return
        data=owner.doc.data
        ratio=data["width"]/max(data["height"],1)
        r=QRectF(self.rect())
        source=source_image(owner)
        with QPainter(self) as p:
            p.setRenderHints(QPainter.RenderHint.Antialiasing|QPainter.RenderHint.SmoothPixmapTransform)
            p.setClipPath(shaped(r,12))
            p.fillRect(r,QColor(ink.inset))
            if style["background"]=='pattern' and style["pattern"] in self.presets:
                pattern(p,r,self.presets.index(style["pattern"]),self.devicePixelRatioF())
            elif style["background"] in ('image','video') and style.get("image"):
                samples=getattr(owner.window(),'samples',None)
                if samples:covered(p,r,samples.get(style["image"],0,max(1,self.width()*2),292))
            elif style["background"]=='solid':
                p.fillRect(r,QColor(style["color"]))
            if source is None or source.isNull():return
            width=min(max(2,r.width()-16),(r.height()-16)*ratio)
            bounds=QRectF(0,0,width,width/ratio)
            bounds.moveCenter(r.center())
            p.translate(bounds.topLeft())
            p.setClipRect(QRectF(0,0,bounds.width(),bounds.height()),Qt.ClipOperation.IntersectClip)
            p.scale(.5,.5)
            w,h=max(2,round(width*2)),max(2,round(2*width/ratio))
            preview=style|dict(opening="none")
            layout=Layout.create(source.width(),source.height(),owner.item or {},preview,w,h)
            pose=layout.pose([],preview,0)
            outer,corner,inner,bar,bezel=decoration(pose,preview)
            self.shadow.draw(p,outer,corner,clamp(preview["shadow"],0.,1.),pose.units)
            from engine.render import _screen_image
            from engine.native_chrome import place
            image,box=_screen_image(source,layout.source)
            place(p,preview,pose,(outer,corner,inner,bar,bezel),image,box,w,h)


class ChoiceGrid(QWidget):
    """Layout with a shared row pitch and SwiftUI's rounding of each grid edge."""
    def __init__(self,owner,entries,kind):
        super().__init__()
        self.kind=kind
        self.buttons=[]
        self.owner=owner
        for entry in entries:
            entry.setParent(self)
            self.buttons.append(entry)
        self._place(290)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,QSizePolicy.Policy.Fixed)

    def resizeEvent(self,ev):
        self._place(self.width())
        super().resizeEvent(ev)

    def _place(self,width):
        nx,gap,sy=3,8,12
        if self.kind=='pattern':nx,gap,sy=max(1,(width+10)//90),10,10
        elif self.kind=='cursor':nx,gap,sy=5,5,6
        elif self.kind=='click':nx,gap,sy=5,6,6
        elif self.kind=='texture':nx,gap,sy=4,8,10
        edge=max(1,(width-gap*(nx-1))/nx)
        if self.kind=='pattern':edge=min(edge,110)
        h={'frame':round(edge/1.45)+20,'pattern':round(edge),'cursor':62,'texture':round(edge)+25,'click':55}.get(self.kind,55)
        for i,b in enumerate(self.buttons):
            x=round((i%nx)*(edge+gap))
            right=round((i%nx+1)*(edge+gap))-gap
            b.setGeometry(x,(i//nx)*(h+sy),right-x,h)
        rows=(len(self.buttons)+nx-1)//nx
        self.setFixedHeight(max(0,rows*(h+sy)-sy))

def desktop_wallpaper():
    """Current local wallpaper, where supported by Windows."""
    import ctypes
    try:
        path=ctypes.create_unicode_buffer(32768)
        if ctypes.windll.user32.SystemParametersInfoW(0x73,len(path),path,0) and path.value:
            from .media import IMAGE
            file=Path(path.value)
            if file.suffix.lower() in IMAGE and not str(file).startswith("\\\\") and file.is_file():
                return file
    except (AttributeError,OSError):
        pass
    return None


class WallpaperStrip(QWidget):
    """EditorWallpaperAccordion uses a weighted row with a separate caption spring."""
    def __init__(self,owner,files,current,choose):
        super().__init__()
        from ui_motion import Motion
        self.setFixedHeight(124)
        paths=files[:8]
        selected=Path(owner.values.get("image") or "") if owner.values["background"]=="image" else None
        if selected in files and selected not in paths:
            paths[-1]=selected
        self.hovered=None
        self.buttons=[WallpaperChoice(owner,f,choose,current,self) for f in paths]
        self.weights=[3.4 if b.selected else 1. for b in self.buttons]
        self.expand=Motion(self,"standard",self.interpolate)
        self.arrange()

    def hover(self,button):
        if self.hovered is button:
            return
        self.hovered=button
        self.start=self.weights
        self.end=[5. if b is button else 3.4 if button is None and b.selected else 1. for b in self.buttons]
        for b in self.buttons:
            b.caption.play(float(b is button or (button is None and b.selected)))
        self.expand.play(1.,start=0.)

    def interpolate(self,v):
        self.weights=[max(.1,a+(b-a)*v) for a,b in zip(self.start,self.end)]
        self.arrange()

    def arrange(self):
        available=max(1,self.width()-4*(len(self.buttons)-1))
        unit=available/sum(self.weights)
        x=0.
        for b,weight in zip(self.buttons,self.weights):
            right=x+unit*weight
            b.setGeometry(round(x),0,round(right)-round(x),124)
            x=right+4

    def resizeEvent(self,event):
        self.arrange()

    def leaveEvent(self,event):
        self.hover(None)


class WallpaperChoice(QAbstractButton):
    def __init__(self,owner,path,choose,current=None,strip=None):
        super().__init__()
        self.owner=owner
        self.path=path
        self.strip=strip
        self.title=tr("当前桌面") if path==current else path.stem
        self.selected=owner.values["background"]=="image" and path==Path(owner.values.get("image") or "")
        if strip:
            from ui_motion import Motion
            self.setParent(strip)
            self.caption=Motion(self,"snappy",lambda _:self.update(),start=float(self.selected))
        self.setAccessibleName(self.title)
        self.setToolTip(self.title if strip or current!=path else self.title+" · "+path.stem)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clicked.connect(lambda:choose(path))
        observe(self,owner)

    def enterEvent(self,event):
        if self.strip:
            self.strip.hover(self)
        super().enterEvent(event)

    def paintEvent(self,event):
        samples=getattr(self.owner.window(),"samples",None)
        if not samples:return
        image=samples.get(str(self.path),0,256,256)
        r=QRectF(self.rect()).adjusted(0,0,0,0 if self.strip else -25)
        with QPainter(self) as p:
            p.setRenderHints(QPainter.RenderHint.Antialiasing|QPainter.RenderHint.SmoothPixmapTransform)
            radius=10 if self.strip else 8
            if self.strip:
                amount=clamp(self.caption.current,0.,1.)
                p.setOpacity(.82+.18*amount)
            p.save()
            p.setClipPath(shaped(r,radius))
            p.fillRect(r,QColor(ink.inset))
            covered(p,r,image)
            p.restore()
            if self.selected:
                p.strokePath(shaped(r.adjusted(1,1,-1,-1),radius),QPen(QColor(ink.action),2))
            else:
                edge=QColor(ink.title)
                edge.setAlphaF(.08)
                p.strokePath(shaped(r.adjusted(.5,.5,-.5,-.5),radius),QPen(edge,.75 if self.strip else 1.))
            if self.strip:
                if amount and r.width()>72:
                    p.setFont(font(11,True))
                    title=p.fontMetrics().elidedText(self.title,Qt.ElideRight,int(r.width())-32)
                    tag=QRectF(7,95+5*(1-amount),p.fontMetrics().horizontalAdvance(title)+18,22)
                    p.setOpacity(amount)
                    p.fillPath(shaped(tag,11),QColor(0,0,0,107))
                    p.setPen(Qt.white)
                    p.drawText(tag,CENTER,title)
                return
            if self.selected:
                badge=QRectF(r.right()-22,5,17,17)
                p.fillPath(shaped(badge,8.5),Qt.white)
                glyph(p,"check",badge.adjusted(3,3,-3,-3),"#292929")
            p.setPen(QColor(ink.secondary))
            p.setFont(font(11))
            p.drawText(QRectF(0,r.height()+5,r.width(),20),CENTER,
                       p.fontMetrics().elidedText(self.title,Qt.TextElideMode.ElideMiddle,self.width()))


class InspectorTile(QAbstractButton):
    def __init__(self,owner,title,key,kind,choice,clicked):
        super().__init__()
        self.owner=owner
        self.key=key
        self.kind=kind
        self.choice=choice
        self.setText(tr(title))
        self.setAccessibleName(self.text())
        self.setCheckable(True)
        self.setChecked(choice)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clicked.connect(lambda:clicked(key))
        self.cache_key=None
        if kind=="frame":
            observe(self,owner)
            self.setToolTip(tr("边框会和屏幕、光标一起缩放并进行 3D 变形"))

    def _mockup(self,p,r):
        import numpy as np
        key=frame_choice(self.key)
        name=NAMES[key]
        level=int(self.choice)
        side=min((86,91,92,110,144),key=lambda a:abs(a-r.width()))
        scale=self.devicePixelRatioF()
        def asset(kind):return native(f'frame-{name}-{kind}-{level}-{side}',scale)
        image=source_image(self.owner)
        if image is None or image.isNull():
            tile=asset("empty")
        else:
            # Recover the input area from black/white runs of the real SwiftUI
            # control. Its shadow, bezel, bar, border and selection stay native.
            ref=(image.cacheKey(),key,scale,side,level,ink.dark)
            if ref!=self.cache_key:
                black,white=asset("black"),asset("white")
                if white.isNull() or black.isNull():return
                size=black.size()
                def pixels(image):
                    bgra=image.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
                    return np.frombuffer(bgra.constBits(),np.uint8).reshape(bgra.height(),bgra.width(),4).astype(np.int16)
                bg=pixels(black)
                mask=np.clip(pixels(white)[:,:,:3]-bg[:,:,:3],0,255)
                yy,xx=np.where(mask[:,:,1]>8)
                if not len(yy):return
                layer=QImage(size,QImage.Format.Format_ARGB32_Premultiplied)
                layer.fill(0)
                with QPainter(layer) as q:
                    q.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
                    covered(q,QRectF(int(xx.min()),int(yy.min()),int(np.ptp(xx))+1,int(np.ptp(yy))+1),image)
                out=black.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied).copy()
                dst=np.frombuffer(out.bits(),np.uint8).reshape(out.height(),out.width(),4)
                dst[:,:,:3]=np.clip(bg[:,:,:3]+(mask.astype(np.int32)*pixels(layer)[:,:,:3]+127)//255,0,255)
                self.image=out
                self.cache_key=ref
            tile=self.image
        if not tile.isNull():
            p.drawImage(r,tile)
            if key in ("mac","macDark","browser","browserDark"):
                self._desktop_bar(p,r,key,tile)

    def _desktop_bar(self,p,r,key,tile):
        # The reference tiles already contain the single-row gradient and
        # centred address field. Sample a clear column to erase just the lights.
        from engine.windows_chrome import caption_buttons
        from engine.window_icon import icon_image
        browser=key.startswith("browser")
        p.save()
        p.translate(r.topLeft())
        p.scale(r.width()/100,r.height()/69)
        def strip(x,width,source,span):
            sx,sy=tile.width()/100,tile.height()/69
            p.drawImage(QRectF(x,9.4,width,4.1),tile,QRectF(source*sx,9.4*sy,span*sx,4.1*sy))
        strip(15.1,12.7,28,4)
        if not browser:
            strip(41.5,17,31,4)
            image=icon_image(self.owner.values.get("frame_icon"))
            if image is not None:
                side=3.8/max(image.width(),image.height())
                w,h=image.width()*side,image.height()*side
                p.drawImage(QRectF(16,11.45-h/2,w,h),image)
            strip(21 if image is not None else 16,16,42,16)
        color=QColor("#A4A4AB" if key.endswith("Dark") else "#6E6E76")
        color.setAlphaF(.82)
        caption_buttons(p,85.2,11.45,5.6,color)
        p.restore()

    def paintEvent(self,event):
        with QPainter(self) as p:
            p.setRenderHints(QPainter.RenderHint.Antialiasing|QPainter.RenderHint.SmoothPixmapTransform)
            r=QRectF(self.rect())
            p.setPen(Qt.PenStyle.NoPen)
            if self.kind=="frame":
                self._mockup(p,r.adjusted(0,0,0,-20))
                face=font(11,self.choice)
                advance=QFontMetrics(face).horizontalAdvance(self.text())
                if advance>r.width()-2:
                    face.setStretch(max(75,round((r.width()-2)*100/advance)))
                p.setFont(face)
                p.setPen(QColor(ink.title if self.choice else ink.secondary))
                p.drawText(QRectF(0,r.height()-14,r.width(),14),CENTER,self.text())
            elif self.kind=="pattern":
                p.save()
                p.setClipPath(shaped(r,6))
                pattern(p,r,self.key,self.devicePixelRatioF(),True)
                p.setFont(font(12 if self.key>=5 else 11))
                pad=25 if self.key>=5 else 16
                box=QRectF(6,r.height()-30,min(p.fontMetrics().horizontalAdvance(self.text())+pad,r.width()-12),24)
                p.setBrush(QColor(0,0,0,140))
                p.drawRoundedRect(box,4,4)
                if self.key>=5:
                    p.setBrush(QColor("white"))
                    p.drawEllipse(QRectF(13,box.center().y()-2.5,5,5))
                    box.adjust(9,0,0,0)
                p.setPen(QColor("white"))
                text=p.fontMetrics().elidedText(self.text(),Qt.TextElideMode.ElideRight,int(box.width()-4))
                p.drawText(box,CENTER,text)
                p.restore()
                pen=QPen(QColor(ink.action) if self.choice else QColor(0,0,0,31),2 if self.choice else 1)
                p.strokePath(shaped(r.adjusted(.5,.5,-.5,-.5),6),pen)
            if self.isDown():
                p.fillPath(shaped(r,6),QColor(0,0,0,14))
            elif self.underMouse() and not self.choice:
                p.fillPath(shaped(r,6),QColor(127,127,127,12))
