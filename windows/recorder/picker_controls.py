"""Interactive native controls for the three transparent capture selectors."""
from __future__ import annotations

import re

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFontMetrics, QIntValidator, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QGraphicsDropShadowEffect, QLineEdit, QWidget

import ui_motion
from . import framing
from .paint import font, glyph, ink, rounded_path
from .widgets import Action, CENTER, LEFT, RIGHT, WA, set_name

K = Qt.Key


class _CardShadow(QGraphicsDropShadowEffect):
    """CaptureSelectionCardTransition fades the single live card and its shadow."""
    def __init__(self,widget):
        super().__init__(widget)
        self.widget = widget
        self.amount = 1.
        self.presented = False
        self.fade = ui_motion.Motion(self,"selectionIn",self.opacity)
        self.fade.finished.connect(self._retire)

    def show_at(self,visible,animated=True):
        if self.presented==visible and animated:
            return
        self.presented = visible
        hint = self.widget.objectName()=="selection.hint"
        self.widget.setAttribute(WA.WA_TransparentForMouseEvents,hint or not visible)
        hidden = self.widget.isHidden()
        if visible:
            self.widget.show()
        self.fade.name = "selectionIn" if visible else "hoverOut"
        instant = not animated or self.widget.c.reduced
        self.fade.play(float(visible),start=float(visible) if instant else 0. if hidden else self.amount)

    def _retire(self):
        if not self.presented:
            self.widget.hide()

    def opacity(self,value):
        self.amount = min(1.,max(0.,value))
        self.update()

    def draw(self,painter):
        painter.save()
        painter.setOpacity(painter.opacity()*self.amount)
        super().draw(painter)
        painter.restore()


def _shadow(widget, radius, shift, alpha):
    effect = _CardShadow(widget)
    widget.shadow = effect
    effect.setBlurRadius(radius)
    effect.setOffset(0,shift)
    effect.setColor(ink("#000000",alpha))
    widget.setGraphicsEffect(effect)


def _surface(p,rect,c,radius,width=1.):
    path = rounded_path(QRectF(rect),radius)
    p.fillPath(path,QColor(c.tools))
    d = width/2
    p.strokePath(rounded_path(QRectF(rect).adjusted(d,d,-d,-d),radius-d),
                 QPen(ink(c.title,.08),width))


class PickerHint(QWidget):
    def __init__(self,owner):
        super().__init__(owner)
        self.owner = owner
        self.c = owner.c
        self.setObjectName("selection.hint")
        self.setAttribute(WA.WA_TransparentForMouseEvents)
        self.setCursor(Qt.CursorShape.CrossCursor)
        _shadow(self,24,12,.36 if self.c.dark else .16)
        self.hide()

    def show_hint(self,available,selection,controls,scale):
        pick,t = self.owner.pick,self.owner.t
        english = self.c.language=="en"
        window = pick.mode == "window"
        if pick.dragging or pick.highlight or (window and (pick.locked or controls)):
            self.shadow.show_at(False,window and not pick.highlight)
            return
        if window:
            title,detail = "点按锁定窗口，按 Tab 换选","点按锁定窗口，按 Tab 换选，按 Esc 取消"
            width = 247 if english else 234
        elif controls is None:
            title,detail = "拖动选择录制区域","拖动选择录制区域，按 Esc 取消"
            width = 214 if english else 179
        elif pick.frame_only:
            title,detail = "按空格选用区域","按空格选用区域，按 Esc 取消"
            width = 253 if english else 166
        else:
            title,detail = "按空格开始录制","按空格开始录制，按 Esc 取消"
            width = 214 if english else 166
        self.title = t(title,title)
        self.setAccessibleName(t(detail,detail))
        self.scale = scale
        w = min(width*scale,available.width())
        h = (40 if window else 44)*scale
        x,y = available.center().x()-w/2,available.center().y()-h/2
        if window:
            y = available.bottom()-h-24
        elif controls is not None:
            gap = 8*scale
            x = min(max(controls.center().x()-w/2,available.left()),available.right()-w)
            y = (controls.bottom()+gap if controls.center().y()>selection.center().y()
                 else controls.top()-gap-h)
            frame = QRectF(x,y,w,h)
            if (not available.adjusted(0,gap,0,-gap).contains(frame)
                    or frame.intersects(selection) or frame.intersects(controls)):
                self.shadow.show_at(False,False)
                return
        # WindowSelectionOverlay rounds its x position explicitly. Area
        # hints retain their fractional origin until device pixel alignment.
        self.setGeometry(int(x+.5) if window else round(x),round(y),round(w),round(h))
        self.shadow.show_at(True,window)
        self.update()

    def paintEvent(self,event):
        s = self.scale
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            _surface(p,self.rect(),self.c,(14 if self.owner.pick.mode=="window" else 10)*s)
            p.setFont(font(13*s,600))
            p.setPen(QColor(self.c.title))
            p.drawText(QRectF(20*s,0,self.width()-72*s,self.height()),CENTER,self.title)
            p.setFont(font(11*s,600))
            p.setPen(ink(self.c.title,.56))
            p.drawText(QRectF(self.width()-45*s,0,25*s,self.height()),CENTER,"esc")


class _CaptureButton(Action):
    """The AppKit CaptureSelectionNativeButton interaction layer."""
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        self.track_only = True
        self.interaction = ui_motion.Motion(self,"capturePressed",self._apply)
        self._state = self._source = self._target = (1.,0.)
        self.pressed.connect(lambda:self._feedback(True))
        self.released.connect(lambda:self._feedback(False))

    def _feedback(self,down):
        if getattr(self,"mode",None)=="display":
            return
        down = down and self.isEnabled()
        hover = self._hover and self.isEnabled()
        target = (.985 if down else 1.008 if hover else 1.,.1 if down else .05 if hover else 0.)
        if self._target==target:
            return
        self._source,self._target=self._state,target
        self.interaction.name="capturePressed" if down else "prompter"
        self.interaction.play(start=1. if self.c.reduced else 0.)

    def _apply(self,value):
        self._state=tuple(x+(y-x)*value for x,y in zip(self._source,self._target))
        self.update()

    def enterEvent(self,event):
        super().enterEvent(event)
        self._feedback(self.isDown())

    def leaveEvent(self,event):
        super().leaveEvent(event)
        self._feedback(self.isDown())

    def draw_background(self,p):
        if self.kind=="primary":
            alpha=.78 if self.isDown() else .92 if self._hover else 1.
            p.fillPath(rounded_path(QRectF(self.rect()),self.radius),ink(self.c.accent,alpha))

    def draw(self,p):
        k,opacity=self._state
        p.save()
        if self.isEnabled() and not (self.c.reduced or ui_motion.reduced()):
            p.translate(self.width()*.5,self.height()*.5)
            p.scale(k,k)
            p.translate(self.width()*-.5,self.height()*-.5)
        self._content(p)
        if opacity>0 and self.isEnabled():
            p.fillPath(rounded_path(QRectF(self.rect()),self.radius),ink(self.c.title,opacity))
        p.restore()

    def _content(self,p):
        super().draw(p)


class _Confirmation(_CaptureButton):
    """Window and display buttons preserve the app's inline key legends."""
    def __init__(self,owner,callback,*,cancel=False):
        super().__init__(owner.c,fn=callback,parent=owner,name="selection.cancel" if cancel else "selection.start",
                         size=13,weight=600,padding=0,radius=10,height=44)
        self.cancel = cancel
        self.mode = owner.pick.mode
        if self.mode=="display":
            self.recorder_feedback("pill")
        self.frame_only = owner.pick.frame_only
        self.track_only = True
        self.disabled_opacity = 1
        self.selected = False

    def _content(self,p):
        c = self.c
        display = self.mode=="display"
        rect = QRectF(self.rect())
        if self.cancel:
            color = ink(c.title,.78 if display else 1)
            key = "Esc" if display else ""
        elif self.selected:
            color = QColor(c.inverse)
            key = "Ctrl+R" if display else "Enter"
            p.fillPath(rounded_path(rect,10),QColor(c.accent))
        else:
            p.fillPath(rounded_path(rect,10),ink(c.title,.1))
            color = ink(c.title,1 if display else .56)
            key = ""
        if display and self.isEnabled() and (self._hover or self.isDown()):
            p.fillPath(rounded_path(rect,10),ink(c.title,.14 if self.isDown() else .09))
        dot = self.selected and not self.cancel and not self.frame_only
        left = 16 if dot else 0
        key_font = font(11,600)
        advance = QFontMetrics(key_font).horizontalAdvance(key) + (8 if key else 0)
        p.setFont(self.font())
        text_width = p.fontMetrics().horizontalAdvance(self.text())
        if text_width+advance+left > rect.width()-6:
            face = p.font()
            face.setStretch(max(75,round((rect.width()-6-advance-left)*100/max(text_width,1))))
            p.setFont(face)
            text_width = p.fontMetrics().horizontalAdvance(self.text())
        x = (rect.width()-text_width-advance-left)*.5
        if dot:
            if display:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(color)
                p.drawEllipse(QPointF(x+4,rect.height()/2),4,4)
            else:
                # CaptureWindowSelection.swift uses the text glyph ●. Its
                # Windows line box includes descent below the visible dot.
                mark = QPainterPath()
                mark.addText(QPointF(),font(14,400,family="Segoe UI Symbol"),"●")
                mark.translate(QPointF(x+5,rect.height()/2)-mark.boundingRect().center())
                p.fillPath(mark,color)
        p.setPen(color)
        p.drawText(QRectF(x+left,0,text_width+1,rect.height()),LEFT,self.text())
        if key:
            color.setAlphaF(color.alphaF()*(.62 if display else .76))
            p.setPen(color)
            p.setFont(key_font)
            p.drawText(QRectF(x+left+text_width,0,advance+1,rect.height()),RIGHT,key)


class PickerControls(QWidget):
    def __init__(self,owner):
        super().__init__(owner)
        self.owner = owner
        self.pick = owner.pick
        self.c,self.t = owner.c,owner.t
        self.region = self.pick.mode == "region"
        self.edited = None
        self.setObjectName("selection.controls")
        self.scale = 1.
        self.setCursor(Qt.CursorShape.ArrowCursor)
        if self.region:
            self._make_area()
        else:
            self.cancel = _Confirmation(self,self.pick.cancel,cancel=True)
            self.cancel.setText(self.t("取消","Cancel"))
            self.cancel.setAccessibleName(self.cancel.text())
            self.cancel.setToolTip(self.t("按 Esc 取消","Press Esc to Cancel"))
            self.start = _Confirmation(self,self.confirm)
        _shadow(self,22 if self.region else 24,10 if self.region else 12,.36 if self.c.dark else .16)
        self.hide()

    def _make_area(self):
        c,t = self.c,self.t
        self._preset = ui_motion.Motion(self,"areaPreset",lambda _:self.update(),self.pick.ratio_index)
        self.ratios = []
        for i,title in enumerate((t("自由","Free"),"16:9","1:1","9:16","4:3")):
            button = _CaptureButton(c,title,fn=lambda index=i:self.choose(index),parent=self,
                            name=f"selection.ratio.{i}",padding=0,radius=8,size=10,weight=600)
            self.ratios.append(button)
        self.lock = _CaptureButton(c,"","line:link",self.lock_ratio,parent=self,isize=14,padding=0,
                           tip=t("锁定宽高比例","Lock Aspect Ratio"),name="selection.link")
        self.fields = []
        for dimension in ("width","height"):
            box = QLineEdit(self)
            box.setAlignment(CENTER)
            box.setValidator(QIntValidator(0,99999,box))
            box.setMaxLength(5)
            box.setTextMargins(0,0,0,0)
            box.setStyleSheet(f"QLineEdit{{background:transparent;border:1px solid transparent;"
                              f"border-radius:6px;color:{c.title};padding:0;}}"
                              f"QLineEdit:focus{{border-color:#FFFFFF;}}")
            title = t("宽度" if dimension=="width" else "高度",dimension.capitalize())
            set_name(box,"selection."+dimension,title)
            box.setPlaceholderText(title)
            box.setAccessibleName(t("录制区域宽度（像素）","Recording area width in pixels") if dimension=="width"
                                  else t("录制区域高度（像素）","Recording area height in pixels"))
            box.installEventFilter(self)
            box.textEdited.connect(lambda text,d=dimension:self._edited(d))
            self.fields.append(box)
        self.cancel = _CaptureButton(c,t("取消","Cancel"),fn=self.pick.cancel,parent=self,
                             name="selection.cancel",padding=0,weight=600)
        title = t("选用区域","Use Area") if self.pick.frame_only else t("开始录制","Start Recording")
        self.start = _CaptureButton(c,title,fn=self.confirm,parent=self,name="selection.start",
                            kind="primary",padding=0,radius=8,weight=600)
        self.cancel.setAccessibleDescription(t("按 Esc 取消区域选择","Press Esc to cancel area selection"))
        self.start.setAccessibleDescription(t("按 Enter 选用区域","Press Enter to use this area") if self.pick.frame_only
                                             else t("按 Enter 开始录制","Press Enter to start recording"))
        for button in [self.lock,self.cancel,self.start,*self.ratios]:
            button.track_only = True
        self._scale_area(.85)

    def _scale_area(self,scale,offset=(0.,0.)):
        self.scale = s = scale
        self._offset = offset
        self.setFixedSize(round(642*s),round(60*s))
        def put(button,x,y,w,h,size=0):
            width,height = round(w*s),round(h*s)
            button.setFixedSize(width,height)
            # AppKit locates each control in the same fractional coordinate
            # system as its toolbar. Only round after adding the card origin.
            button.move(round(offset[0]+x*s)-round(offset[0]),
                        round(offset[1]+(60-y-h)*s)-round(offset[1]))
            if size:
                button.setFont(font(max(6,round(size*s)),600))
        for i,button in enumerate(self.ratios):
            put(button,12+48*i,14,46,32,12)
        put(self.lock,334,16,28,28)
        self.lock.isize = round(16*s)
        put(self.fields[0],270,14,60,28,14)
        put(self.fields[1],366,14,60,28,14)
        put(self.cancel,444,8,62,44,13)
        put(self.start,510,8,124,44,13)

    def choose(self,index):
        self.owner.setFocus()
        self.edited = None
        self.pick.select_index(index)

    def _edited(self,dimension):
        self.edited = dimension
        if self.pick.ratio:
            i = int(dimension=="height")
            value = self.fields[i].text()
            if value and int(value) >= 64:
                num = int(value)
                other = num*self.pick.ratio if i else num/self.pick.ratio
                self.fields[1-i].setText(str(round(other/2)*2))

    def eventFilter(self,obj,event):
        if event.type()==QEvent.Type.KeyPress and obj in self.fields:
            if event.key()==K.Key_Escape:
                self.edited = None
                self.owner.setFocus()
                self.pick.refresh()
                return True
            if event.key() in (K.Key_Return,K.Key_Enter,K.Key_Tab,K.Key_Backtab):
                if self.apply_size():
                    if event.key() in (K.Key_Tab,K.Key_Backtab):
                        other = self.fields[1-self.fields.index(obj)]
                        other.setFocus()
                        other.selectAll()
                    else:
                        self.owner.setFocus()
                return True
        return super().eventFilter(obj,event)

    def apply_size(self):
        if not self.region or not self.edited:
            return True
        if not self.pick.box:
            return False
        w,h = (int(e.text() or 0) for e in self.fields)
        bounds = self.owner.mapping.native
        ratio = self.pick.ratio
        def invalid(index):
            self.fields[index].setFocus()
            self.fields[index].selectAll()
            return False
        if not 64 <= w <= bounds.w:
            return invalid(0)
        if not 64 <= h <= bounds.h:
            return invalid(1)
        if ratio:
            if self.edited=="height":
                w = h*ratio
                if not 64 <= w <= bounds.w:
                    return invalid(1)
            else:
                h = w/ratio
                if not 64 <= h <= bounds.h:
                    return invalid(0)
        self.edited = None
        self.pick.set_region(framing.resize(bounds,self.pick.box,w,h,ratio))
        return True

    def lock_ratio(self):
        if self.pick.box is None:
            return
        if self.pick.ratio:
            self.pick.select_index(0)
        else:
            self.pick.ratio = self.pick.box.w/self.pick.box.h
            self.pick.refresh()

    def confirm(self):
        if self.apply_size():
            self.pick.confirm(self.owner)

    def _display(self):
        t = self.t
        d = self.owner.display
        w,h = d.rect[2:]
        hz = round(getattr(d,"refresh_rate",None) or self.owner.screen().refreshRate())
        self.title = re.sub(rf"\s*(?:·\s*)?{w}\s*[×xX]\s*{h}\s*$","",d.name).strip() or d.name
        self.detail = f"{w} × {h} · {hz} Hz"
        english = self.c.language == "en"
        select = t("选择此显示器","Select This Display")
        record = t("开始录制","Start Recording")
        # Both action labels share the same allocation in DisplaySelectionOverlay.
        button = 178 if english else 130
        cancel = 98 if english else 80
        line = max(QFontMetrics(font(14,600)).horizontalAdvance(self.title),
                   QFontMetrics(font(11,500)).horizontalAdvance(self.detail),
                   113 if w>=1000 and h>=1000 else 106)
        fixed = 49+14+cancel+6+button+8
        width = min(self.owner.width()-16,fixed+line)
        self.setFixedSize(width,60)
        self.cancel.setFixedSize(cancel,44)
        self.cancel.setToolTip(t("按 Esc 取消","Press Esc to cancel"))
        self.start.setFixedSize(button,44)
        self.start.move(width-8-button,8)
        self.cancel.move(self.start.x()-6-cancel,8)
        self.start.selected = self.pick.chosen_display is self.owner
        self.start.setText(record if self.start.selected else select)
        self.start.setAccessibleDescription("Ctrl+R" if self.start.selected else "")

    def _window(self):
        t,window = self.t,self.pick.window
        self.setFixedSize(406,56)
        self.title = getattr(window,"app_name",None) or window.name
        hint = getattr(window,"title",None) or window.name
        self.detail = hint if hint and hint != self.title else f"{window.rect[2]} × {window.rect[3]}"
        self.cancel.setFixedSize(60,38)
        self.cancel.move(198,9)
        self.start.setFixedSize(136,38)
        self.start.move(262,9)
        selected = self.pick.locked
        self.start.selected = selected
        self.start.setEnabled(selected)
        label = (t("选用窗口","Use Window") if self.pick.frame_only else t("开始录制","Start Recording"))
        self.start.setText(label if selected else t("单击窗口以锁定","Click to Lock Window"))
        self.start.setAccessibleDescription("Enter" if selected else "")

    def update_state(self,scale=1.,offset=(0.,0.)):
        pick,t,c = self.pick,self.t,self.c
        if self.region:
            if self.scale != scale or self._offset != offset:
                self._scale_area(scale,offset)
            if self._preset.end != pick.ratio_index:
                animate = self.isVisible() and not c.reduced
                self._preset.play(pick.ratio_index, start=None if animate else pick.ratio_index)
            for i,button in enumerate(self.ratios):
                chosen = pick.ratio_index==i
                button.color = QColor(c.title) if chosen else ink(c.title,.65)
                button.setAccessibleDescription(t("已选择","Selected") if chosen else t("未选择","Not Selected"))
                button.update()
            linked = pick.ratio is not None
            self.lock.icon_color = QColor(c.title) if linked else ink(c.title,.55)
            self.lock.setAccessibleDescription(t("已锁定","Locked") if linked else t("未锁定","Unlocked"))
            self.lock.setToolTip(t("宽高比例已锁定","Aspect Ratio Locked") if linked else
                                 t("宽高比例未锁定","Aspect Ratio Unlocked"))
            self.lock.update()
            if not self.edited and pick.box:
                for i,field in enumerate(self.fields):
                    field.setText(str(pick.box.rect[2+i]))
        elif pick.mode == "window":
            self._window()
        else:
            self._display()
        self.start.setAccessibleName(self.start.text())
        self.update()

    def _line(self,p,text,face,color,rect):
        p.setPen(QColor(color))
        p.setFont(face)
        shown = p.fontMetrics().elidedText(text,Qt.TextElideMode.ElideRight,round(rect.width()))
        p.drawText(rect,LEFT,shown)

    def paintEvent(self,event):
        c,s = self.c,self.scale
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            _surface(p,self.rect(),c,14*s,s)
            if self.region:
                p.fillPath(rounded_path(QRectF(262*s,14*s,172*s,32*s),8*s),ink(c.title,.09))
                p.fillPath(rounded_path(QRectF((12+48*self._preset.current)*s,14*s,46*s,32*s),8),
                           ink(c.accent,.10))
            elif self.pick.mode=="window":
                icon = self.pick.window_icon
                if icon is None:
                    glyph(p,"line:window",29,28,30,ink(c.title,.55))
                else:
                    p.save()
                    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
                    p.setClipPath(rounded_path(QRectF(14,13,30,30),7))
                    factor=30./max(icon.width(),icon.height())
                    w,h=icon.width()*factor,icon.height()*factor
                    p.drawImage(QRectF(29-w/2,28-h/2,w,h),icon)
                    p.restore()
                self._line(p,self.title,font(13,600),c.title,QRectF(52,10,144,17))
                self._line(p,self.detail,font(11,400),ink(c.title,.56),QRectF(52,29,144,15))
            else:
                glyph(p,"display",28,30,20,c.accent if self.start.selected else c.secondary)
                width = self.cancel.x()-49-14
                self._line(p,self.title,font(14,600),c.title,QRectF(49,13,width,17))
                self._line(p,self.detail,font(11,500),c.secondary,QRectF(49,32,width,14))
