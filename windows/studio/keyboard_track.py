"""DogSC EditorKeyboardTimeline. Only stored activity categories and source clocks enter this view."""
from __future__ import annotations

from PySide6.QtCore import Qt,QRectF
from PySide6.QtGui import QColor,QFont,QFontMetricsF
from PySide6.QtWidgets import QWidget,QHBoxLayout,QVBoxLayout,QLabel

from .document import clamp,finish,frame_rate
from .theme import glyph,ink,tr,font,tool,icon
from .timeline_metrics import nearest


def clips(doc):
    return sorted((e for e in doc.data["effects"] if e.get("type")=="key"),
                  key=lambda e:e["start"])


def label(item):
    if item.get("activity")=="typing":return tr("正在输入")
    return item.get("text") or ""


def timestamp(item):
    cs=max(0,int(item["start"]*100))
    return f"{cs//6000:02d}:{cs//100%60:02d}.{cs%100:02d}"


def title(item,action):
    if action=="visibility":return "显示这处提示" if item.get("hidden") else "隐藏这处提示"
    if action=="mute":return "恢复这处按键声" if item.get("muted") else "静音这处按键声"
    return "移除此处按键"


def apply(editor,item,action):
    doc=editor.doc
    item=doc.lookup(item["id"])
    if not item or item.get("type")!="key" or doc.locked(item):return
    if action=="mute" and item.get("activity")!="typing":return
    if action=="remove":
        hide_actions(editor.timeline)
        doc.choose(item)
        doc.delete()
        return
    key={"visibility":"hidden","mute":"muted"}[action]
    with doc.edit("按键提示"):
        item[key]=not item.get(key,False)
    popup=editor.timeline._key_popover
    if popup and popup.isVisible():
        popup.content.refresh(item)
        popup.reposition()


def select(timeline,item,*,seek=True):
    doc=timeline.doc
    timeline.set_keys_expanded(True)
    if doc.selection!=[item["id"]]:
        doc.choose(item)
        timeline.selected.emit()
    if seek:
        time=doc.position if item["start"]<=doc.position<finish(item) else item["start"]+min(.39,item["duration"]*.58)
        timeline.seek.emit(time)
    timeline.update()


def trim_edge(tl,item,leading,delta,event):
    from engine.keyboard_native import limits
    start,end=item["start"],finish(item)
    origin=start if leading else end
    minimum=min(.05,item["duration"])
    lo,hi=limits(tl.doc.data,item)
    if leading:hi=max(start,end-minimum)
    else:lo=min(end,start+minimum)
    target=tl.snap(origin+delta,event,item["id"],initial=(origin,),limits=(lo,hi))
    if tl.snap_line is None:
        half=.5/frame_rate(tl.doc.data,tl.doc.position)
        if abs(delta)<half:target=origin
        elif target-lo<=half:target=lo
        elif hi-target<=half:target=hi
        else:target=clamp(tl._frame_time(target),lo,hi)
    tl.doc.trim(item,target,leading,dragging=True)
    tl.seek.emit(target)


class KeyActions(QWidget):
    """KeyboardHintClipActions shared with the inspector. Only the popover has navigation."""
    def __init__(self,editor,item,parent=None,*,navigation=False):
        super().__init__(parent)
        self.editor=editor
        self.navigation=navigation
        self.setAccessibleName(tr("管理按键"))
        layout=QHBoxLayout(self)
        pad=6 if navigation else 0
        self.setFixedHeight(26+2*pad)
        layout.setContentsMargins(pad,pad,pad,pad)
        layout.setSpacing(3)
        self.buttons={}
        def add(action,symbol,tip,callback):
            tint=("#FF453A" if ink.dark else "#FF3B30") if action=="remove" else ink.body
            b=tool("timeline."+symbol,tip,callback,26,15,tint)
            if action in ("visibility","mute","remove"):
                b.setProperty("accessibilityIdentifier","editor.keyboard.clip."+action)
            self.buttons[action]=b
            layout.addWidget(b)
        if navigation:add("previous","left","上一处按键",lambda:self.jump(-1))
        self.name=QLabel()
        self.name.setFont(font(12,True))
        self.name.setFixedHeight(15)
        self.name.setStyleSheet("color:"+ink.title+";background:transparent;font-size:12px;font-weight:600")
        # SwiftUI rounds the 5.5 pt inset in a 26 pt row to its upper pixel.
        title_box=QVBoxLayout()
        title_box.setContentsMargins(0,1,0,0)
        title_box.addWidget(self.name)
        layout.addLayout(title_box)
        layout.addSpacing(3)
        self.stamp=QLabel()
        stamp_font=font(12,mono=True)
        stamp_font.setWeight(QFont.Weight.Medium)
        self.stamp.setFont(stamp_font)
        # Native 11.5 pt monospaced timestamps occupy 57 × 14 points (editor-keys/manage).
        self.stamp.setStyleSheet("color:"+ink.secondary+";background:transparent;font-weight:500;font-size:12px")
        self.stamp.setFixedSize(57,14)
        layout.addWidget(self.stamp)
        if navigation:
            add("next","right","下一处按键",lambda:self.jump(1))
            divider=QWidget()
            divider.setFixedSize(1,15)
            divider.setStyleSheet("background:"+ink.divider)
            layout.addSpacing(3)
            layout.addWidget(divider)
            layout.addSpacing(3)
        else:layout.addStretch()
        add("visibility","eye",title(item,"visibility"),lambda:self.trigger("visibility"))
        add("mute","sound",title(item,"mute"),lambda:self.trigger("mute"))
        add("remove","trash",title(item,"remove"),lambda:self.trigger("remove"))
        self.refresh(item)

    def refresh(self,item):
        self.item_id=item["id"]
        self.name.setText(label(item))
        self.name.setMinimumWidth(24 if item.get("activity") not in (None,"typing") else 0)
        self.stamp.setText(timestamp(item))
        self.buttons["mute"].setVisible(item.get("activity")=="typing")
        for action,symbol in (("visibility","eyeOff" if item.get("hidden") else "eye"),
                              ("mute","mute" if item.get("muted") else "sound")):
            b=self.buttons[action]
            b.setIcon(icon("timeline."+symbol,15,ink.body))
            b.setProperty("glyph","timeline."+symbol)
            b.setAccessibleName(tr(title(item,action)))
            b.setToolTip(b.accessibleName())
        if self.navigation:
            items=clips(self.editor.doc)
            self.buttons["previous"].setEnabled(bool(items and self.item_id!=items[0]["id"]))
            self.buttons["next"].setEnabled(bool(items and self.item_id!=items[-1]["id"]))
        self.layout().invalidate()
        self.layout().activate()
        self.updateGeometry()

    def trigger(self,action):
        item=self.editor.doc.lookup(self.item_id)
        if item:
            apply(self.editor,item,action)
            if action!="remove":self.refresh(item)

    def jump(self,direction):
        items=clips(self.editor.doc)
        index=next((i for i,e in enumerate(items) if e["id"]==self.item_id),None)
        if index is None or not 0<=index+direction<len(items):return
        item=items[index+direction]
        tl=self.editor.timeline
        select(tl,item)
        self.refresh(item)
        popup=tl._key_popover
        if popup:
            popup.anchor_rect=anchor(tl,item)
            popup.reposition()


def anchor(timeline,item):
    x=clamp(timeline.x(item["start"])+4,timeline.left,timeline.x(timeline.duration)-2)
    return QRectF(x,timeline.ruler_height+2,2,timeline.key_height-4)


def hide_actions(timeline):
    if timeline._key_popover:timeline._key_popover.close()


def manage(timeline,item):
    from .popover import EditorPopover
    hide_actions(timeline)
    select(timeline,item)
    body=KeyActions(timeline.window(),item,navigation=True)
    popup=EditorPopover(timeline,body,edge="bottom",anchor_rect=anchor(timeline,item),animates_entrance=True)
    timeline._key_popover=popup
    def closed():
        if timeline._key_popover is popup:timeline._key_popover=None
    popup.dismissed.connect(closed)
    popup.popup()
    return popup


def context(editor,item):
    def call(action):return lambda:apply(editor,item,action)
    actions=["visibility"]
    if item.get("activity")=="typing":actions.append("mute")
    actions.append("remove")
    return [("管理按键",lambda:manage(editor.timeline,item)),None,
            *((title(item,action),call(action) if not editor.doc.locked(item) else None) for action in actions)]


def draw(tl,p,row,rect):
    """EditorKeyboardTimeline.clipButton / clipLabel / grip."""
    from .timeline import LEFT,pill,tone,label_font
    clip_box=rect.adjusted(tl.left,0,0,0)
    p.save()
    p.setClipRect(clip_box,Qt.ClipOperation.IntersectClip)
    selected=set(tl.doc.selection)
    scale=p.device().devicePixelRatioF()
    def pixel(value):return nearest(value*scale)/scale
    if not row.entries:
        p.setPen(QColor(ink.secondary))
        p.setFont(font(11))
        p.drawText(clip_box.adjusted(6,0,0,0),LEFT,tr("按键已移除，可撤销"))
    for item in sorted(row.entries,key=lambda e:(e["id"] in selected,e["id"]==tl.hover_item)):
        length=item["duration"]*tl.pps
        size=max(2.,length-min(3.,length*.12))
        x=tl.x(item["start"])
        size=pixel(x+size)-pixel(x)
        x=pixel(x)
        if x+size<clip_box.left()-8 or x>clip_box.right()+8:continue
        emphasis=item["id"] in selected
        active=emphasis or item["id"]==tl.hover_item
        short=size<36
        box=QRectF(x,rect.y()+3,size,rect.height()-6)
        tl.slots.append((box,item))
        mid=box.center().y()
        p.save()
        if item.get("hidden") and not emphasis:p.setOpacity(.58)
        if emphasis:color=ink.action
        elif size<21 or item.get("hidden"):color=tone(ink.title,.22 if size<21 else .065)
        else:
            rgb=zip(QColor(ink.sheet).getRgb()[:3],QColor(ink.title).getRgb()[:3])
            color=QColor(*(nearest(a+(b-a)*.065) for a,b in rgb))
        pill(p,box,color,6)
        tint=ink.inverse if emphasis else ink.title
        inset=min(10. if active and not short else 7.,size*.22)
        room=size-2*inset
        if room>=12:
            typing=item.get("activity")=="typing"
            hidden=item.get("hidden")
            muted=typing and item.get("muted") and room>=42
            left=x+inset
            for symbol,limit in (("eyeOff" if hidden else "keyboard" if typing else "",13 if hidden else 14),
                                 ("mute" if muted else "",12)):
                if symbol:
                    side=min(limit,room*.72)
                    glyph(p,"timeline."+symbol,QRectF(left,mid-side/2,side,side),tint)
                    left+=side+4
            available=room-(18 if hidden or typing else 0)-(16 if muted else 0)
            if available>=(50 if typing else 12):
                text=label(item)
                if available<24:text=text[-1:]
                elif available<46:text=text.replace(" ","")
                p.setPen(QColor(tint))
                f=label_font(p,11.5)
                width=QFontMetricsF(f).horizontalAdvance(text)
                if width>available:f=label_font(p,11.5*max(.72,available/width))
                p.setFont(f)
                p.drawText(QRectF(left,box.y(),available,box.height()),LEFT,text)
        p.restore()
        if active:
            line=min(13.,max(2.,box.height()*.44))
            tint=ink.inverse if emphasis or short else ink.secondary
            for center in (x-3.5 if short else x+4.5,x+size+3.5 if short else x+size-4.5):
                if short:
                    height=min(box.height()*.75,22)
                    pill(p,QRectF(center-3.5,mid-height/2,7,height),ink.action,3.5)
                pill(p,QRectF(center-.8,mid-line/2,1.6,line),tint,.8)
    p.restore()

