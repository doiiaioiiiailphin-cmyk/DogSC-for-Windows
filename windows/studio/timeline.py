"""DogSC timeline. One output clock for clips, ruler, scrubbing and overview."""

from __future__ import annotations
import math
from functools import lru_cache
from pathlib import Path
from PySide6.QtCore import Qt, QRectF, QPointF, Signal
from PySide6.QtGui import QPainter, QPainterPath, QPen, QColor, QFont, QCursor, QPixmap, QFontMetricsF
from PySide6.QtWidgets import QWidget, QLineEdit
from ui_motion import Motion
from .theme import ink, tr, font, glyph, color_artwork
from .timeline_menu import menu
from .document import AUXILIARY, clamp, track, finish, timecode, frame_rate, frame_time
from .timeline_waveform import audio_clip_path, envelope, wave_path, has_audio
from .timeline_frames import cached_frame,filmstrip_neighbors
from .timeline_markers import display_name
from .timeline_snap import MagneticSnap
from .timeline_hints import label_control,help_at
from .timeline_incoming import Incoming
from . import timeline_ranges, timeline_movement, timeline_drop, timeline_selection
from .timeline_tracks import (AUDIO as AUDIO_LANES, EFFECTS, MOTION, VISUAL, GROUPS, Row,
                              TrackPreferences, fit_rows, lane_rows, menu_rows)
from .timeline_metrics import (MAX_ZOOM, WAVE_BAND, CORNER, Overview, nearest,
                               ruler_layers, ruler_label, ticks, duration_label, face, film_tiles)

TRACK_NAMES = {
    "key": ("按键","timeline.keyboard"),
    "text": ("标题", "timeline.title"),
    "motion": ("动效", "timeline.spark"),
    "sticker": ("画面叠加", "timeline.layers"),
    "subtitle": ("字幕", "timeline.caption"),
    "marker": ("标记", "bookmark"),
    "screen": ("画面", "timeline.pictureTrack"),
    "zoom": ("运镜", "timeline.zoom"),
    "tilt": ("3D","timeline.cube"),
    "camera": ("镜头", "timeline.video"),
    "camera_sync": ("摄像同步", "timeline.wave"),
    "screen_effects":("画面效果","timeline.lens"),
    "blur": ("柔化", "timeline.focus"),
    "cursor": ("光标", "timeline.pointer"),
    "music": ("配乐", "timeline.music"),
    "voiceover": ("旁白", "timeline.music"),
    "sound": ("音效", "timeline.wave"),
}
EFFECT_NAMES = {
    "tilt": "屏幕 3D",
    "zoom": "缩放",
    "spotlight": "聚光",
    "blur": "柔化",
    "marker": "标记",
    "motion": "动效",
    "audio": "配乐",
    "image": "贴图",
    "video": "画中画",
    "camera_motion":"摄像头",
    "screen_effects":"画面效果",
}
CENTER = Qt.AlignmentFlag.AlignCenter
LEFT = Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft


def pill(p, rect, color, r=5):
    path = QPainterPath()
    path.addRoundedRect(rect, r, r)
    p.fillPath(path, QColor(color))


def stroke(p, color, width=1):
    p.setPen(QPen(QColor(color), width))


def tone(value, opacity):
    color = QColor(value)
    color.setAlphaF(opacity)
    return color


def _crossfade(first, second, progress):
    a, b = QColor(first), QColor(second)
    if progress <= 0.:
        return a
    if progress >= 1.:
        return b
    return QColor.fromRgbF(*(x + (y-x)*progress for x,y in zip(a.getRgbF(),b.getRgbF())))


@lru_cache(maxsize=24)
def _sheet_rgb(sheet,title,scale):
    # SkyInk.sheetTone: NSColor.blended uses calibrated RGB (gamma 1.8).
    # Interpolate there and only quantize after returning to display sRGB.
    def generic(v):
        x=v/255.
        linear=x/12.92 if x<=.04045 else ((x+.055)/1.055)**2.4
        return linear**(1/1.8)
    def srgb(x):
        linear=x**1.8
        return nearest(255*(12.92*linear if linear<=.0031308 else 1.055*linear**(1/2.4)-.055))
    a=QColor(sheet).getRgb()[:3]
    b=QColor(title).getRgb()[:3]
    return tuple(srgb(generic(u)*(1-scale)+generic(v)*scale) for u,v in zip(a,b))


def sheet_tone(amount):
    return QColor(*_sheet_rgb(ink.sheet,ink.title,amount*(1.3 if ink.dark else 1.)))


def plate_color(key):
    return sheet_tone({"screen":.108, "sticker":.108, "subtitle":.079, "text":.185,
                       "music":.125,"voiceover":.125,"sound":.125}.get(key,.046))


def label_font(p, size, bold=False, digits=False):
    # SwiftUI uses point lengths in the window coordinate system. Physical
    # point conversion keeps fractional design sizes at every DPI setting.
    f = font(mono=digits)
    f.setPointSizeF(size * 72 / max(1,p.device().logicalDpiY()))
    f.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    f.setWeight(QFont.Weight.DemiBold if bold else QFont.Weight.Medium)
    if digits:
        f.setStretch(114 if bold else 104)
    elif size!=nearest(size):
        # Preserve fractional SwiftUI advances on integer-size Qt backends.
        f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing,size-nearest(size))
    return f


def rounded_path(r, radius):
    path = QPainterPath()
    radius = max(0.,min(radius, r.width()/2,r.height()/2))
    path.addRoundedRect(r, radius, radius)
    return path


def rim(p, r, radius, color, width):
    d = min(width, r.width()/2) * .5
    p.strokePath(rounded_path(r.adjusted(d,d,-d,-d),max(0.,radius-d)),QPen(QColor(color),2*d))


def grips(p, frame, primary, film, *, hovered=False):
    # TimelineDrawingView.outline and TimelineTrimGrip.
    inside = frame.width() >= 36
    if hovered and not inside:
        return
    area = face(frame)
    radius = min(CORNER,area.width()/3)
    if film and not hovered:
        rim(p,area,radius,ink.action,1.2)
        if area.width() > 8:
            rim(p,area.adjusted(1.2,1.2,-1.2,-1.2),max(0.,radius-1.2),tone(ink.inverse,.94),.9)
    height = min(30.,max(1.,area.height()-5)) if inside else min(area.height()*.75,30 if primary else 22)
    length = min(13.,max(2.,height*.44))
    for x in (area.left() if inside else area.left()-7, area.right()-7 if inside else area.right()):
        strip = QRectF(x,area.center().y()-height/2,7.,height)
        pill(p,strip,ink.action,3.5)
        if film or not inside or hovered:
            rim(p,strip,3.5,tone(ink.inverse,.92),.8)
        pill(p,QRectF(x+2.7,area.center().y()-length/2,1.6,length),ink.inverse,.8)


MOVEMENT_MIME = "application/x-dogsc-movement"


def movement_mode(mime):
    if mime.hasFormat(MOVEMENT_MIME):
        value = bytes(mime.data(MOVEMENT_MIME))
        if value in (b"push", b"pull", b"hold"):
            return value.decode("ascii")
    return None


class Timeline(QWidget):
    displayMode = Signal(bool)
    seek = Signal(float)
    scrubStarted = Signal()
    scrubEnded = Signal()
    skim = Signal(float)
    selected = Signal()
    context = Signal(object, object, float)
    dropPath = Signal(str, float, str)
    dropTitle = Signal(object,float)
    dropMovement = Signal(str, float)
    createMovement = Signal(str, float, float)
    dropSpan = Signal(str, float, str, object)
    zoomLevel = Signal(float)
    editError = Signal(str)
    doubleClicked = Signal(object)
    addMarker = Signal(float,float)

    def __init__(self, doc, samples, parent=None, *, settings=None):
        super().__init__(parent)
        self.doc = doc
        self.samples = samples
        self._scrub_surface = None
        self.samples.ready.connect(self._samples_ready)
        self.setObjectName("timeline")
        self.setAccessibleName(tr("时间线"))
        self.setMinimumHeight(132)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.setAcceptDrops(True)
        self.mode = "select"
        self.snapping = True
        self._show_wave = False
        self._wave_expansion = Motion(self,"fade",lambda _:self.update())
        self._film_fade = Motion(self,"crossfade",lambda _:self.update())
        self._header_hot = {name:Motion(self,"micro",lambda _:self.update()) for name in ("tracks","fold")}
        self._clip_hot = {}
        self._lane_hot = {}
        self._lane_button = self._lane_pressed = None
        self.hover_enabled = True
        self.hover_x = None
        self.hover_lane = None
        self.hover_track = self.creation = None
        self.hover_item = None
        self.hover_overview = False
        self._overview_marks = None
        self._scissors = None
        self._marker_field = None
        self._marker_draft = None
        self._marker_alt = False
        self._junction = None
        self._track_popover = None
        self._key_popover = None
        self.keys_expanded = False
        self._source_names = {}
        self._source_ordinals = {}
        self.drag = None
        self._scrubbing = False
        self.select_box = None
        self._sweep = self._range_anchor = self._click_id = None
        self._overlay_drag = None
        self.show_tracks = True
        self.zoom = 1.0
        self.scroll = 0.0
        self.gutter = 106
        self.compression = 0.
        self.panel_extent = None
        self.max_y = 0.
        self.review_ranges = []
        self.folded = set()
        self._preferences = TrackPreferences(self,settings) if settings is not None else None
        self._all_layers = False
        self._projected = []
        self._selected_lane_item = None
        self._show_lane_item = None
        self._recording_lane = None
        self.scroll_y = 0.0
        self.slots = []
        self.track_rects = []
        self.snap_line = None
        self.magnet = MagneticSnap()
        self._pulse = Motion(self, "magneticSnap", lambda _: self.update(), start=1.)
        self.drag_line = None
        self.drop_target = None
        self.primary_draft = None
        self.incoming=Incoming(self)
        self.cache_ranges = []
        self.cache_inflight = []
        self.cache_writing = None
        self.extra = set()
        from .camera_sync import SyncLane
        self.sync_lane=SyncLane(self)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self._wheel = 0.0
        self._last_skim = None

    @property
    def show_wave(self):
        return self._show_wave

    @show_wave.setter
    def show_wave(self, state):
        if bool(state)==self._show_wave:
            return
        self._show_wave=bool(state)
        target=float(self._show_wave)
        self._wave_expansion.play(target,start=None if self.isVisible() else target)
        self._film_fade.play(target,start=None if self.isVisible() else target)

    def _header_hover(self,point):
        center=18+(self.ruler_height-18)/2
        for name,animation in self._header_hot.items():
            x=8.5 if name=="tracks" else self.gutter-28 if self.show_tracks else (self.gutter+2.5)/2-11
            on=bool(point is not None and QRectF(x,center-11,22,22).contains(point)
                    and (name!="tracks" or self.show_tracks))
            if animation.end!=float(on):
                animation.play(float(on))

    def _clip_hover(self,ident):
        self._change_hover(self._clip_hot,self.hover_item,ident,"contact")
        self.hover_item=ident

    def _change_hover(self,animations,previous,ident,curve):
        if previous==ident:
            return
        old=animations.get(previous)
        if old:
            old.play(0.)
        if ident is None:
            return
        if ident not in animations:
            motion=Motion(self,curve,lambda _:self.update())
            animations[ident]=motion
            def retire():
                if motion.end==0. and animations.get(ident) is motion:
                    animations.pop(ident)
                    motion.deleteLater()
            motion.finished.connect(retire)
        animations[ident].play()

    @staticmethod
    def _lane_identity(row):
        # Layers and audio lanes can share a track type. A packed lane
        # has just one label, owned by its first row.
        return row.key,row.layer,row.audio_lane,row.group

    @staticmethod
    def _lane_control(action,row):
        if row is not None and action in ("lock","eye"):
            return (action,*Timeline._lane_identity(row))
        return None

    def _lane_hover(self,control):
        self._change_hover(self._lane_hot,self._lane_button,control,"micro")
        self._lane_button=control

    @property
    def left(self):
        return self.gutter + 12.0

    @property
    def span(self):
        return max(4.0, self.width() - self.left - 12.0)

    @property
    def duration(self):
        return max(self.doc.duration, 0.001)

    @property
    def visible(self):
        return self.duration / self.zoom

    @property
    def pps(self):
        return self.span / self.visible

    def x(self, t):
        return self.left + (t - self.scroll) * self.pps

    def at(self, x):
        return clamp((x - self.left) / self.pps + self.scroll, 0.0, self.duration)

    def fit(self):
        self.set_zoom(1.0)
        self.scroll_y = 0

    def set_zoom(self, value, anchor=None):
        if anchor is None:
            anchor = (self.doc.position if self.scroll<=self.doc.position<=self.scroll+self.visible
                      else self.scroll+self.visible/2)
        fraction = clamp((anchor - self.scroll) / self.visible, 0, 1)
        self.zoom = clamp(value if math.isfinite(value) else 1., 1.0, MAX_ZOOM)
        self.scroll = clamp(anchor - fraction * self.visible, 0, self.duration - self.visible)
        self.zoomLevel.emit(100 * math.log(self.zoom) / math.log(MAX_ZOOM))
        self.update()

    def slider_zoom(self, v):
        self.set_zoom(MAX_ZOOM ** clamp(v / 100.0,0.,1.))

    def ensure_visible(self):
        if self.doc.position < self.scroll or self.doc.position > self.scroll + self.visible:
            self.scroll = clamp(self.doc.position - 0.15 * self.visible, 0.0, self.duration - self.visible)
        self.update()

    def available(self):
        used = {track(i) for i in self.doc.items(auxiliary=True)} | self.extra
        if self.doc.data.get("keys_managed"):
            used.add("key")
        if self.sync_lane.active():
            used.add("camera_sync")
        if getattr(getattr(self.window(),"voiceover",None),"active",False):
            used.add("voiceover")
        used.update(("screen", "zoom"))
        return [k for k in TRACK_NAMES if k in used and k!="marker"]

    def toggle_track(self,key,field):
        if key=="key" and field=="hidden":
            return self.set_keys_expanded(not self.keys_expanded)
        with self.doc.edit("轨道"):
            entries=self.doc.data[field]
            if key in entries:
                entries.remove(key)
            else:
                entries.append(key)
                self.doc.choose(*(item for item in self.doc.selected() if track(item)!=key))
        self.selected.emit()
        self.update()

    def show_all_tracks(self, *, manager=True):
        if self.drag:
            self.cancel_drag()
        available=set(self.available())
        if manager and "key" in available:self.set_keys_expanded(True)
        self.extra.add("tilt")
        if any(c.get("camera") for c in self.doc.data["clips"]):
            self.extra.add("camera")
        if not manager:
            # The timeline background menu restores the visibility mask
            # without changing collapsed groups or the temporary key row.
            self.doc.track_visibility()
            self._rows_changed()
            return
        # The track manager only reveals post lanes represented in this document.
        targets=set(MOTION+EFFECTS)
        for keys in TrackPreferences.post.values():
            if available.intersection(keys):
                targets.update(keys)
        self.doc.track_visibility(targets)
        self.folded.clear()
        self._rows_changed()

    def rename_marker(self,marker):
        if not marker or marker["duration"]<=0 or self.doc.locked(marker):
            return
        if self._marker_field:
            self._finish_marker(True)
        field = QLineEdit(self)
        field.setAccessibleName(tr("标记名称"))
        field.setObjectName("editor.timeline.markerName")
        field.setFrame(False)
        field.setFont(font(11))
        field.setAlignment(CENTER)
        field.setStyleSheet(f"QLineEdit{{border:none;padding:0;color:{ink.title};background:{ink.accent};}}")
        field.setText(display_name(marker))
        self._marker_field = field
        field.setProperty("markerId",marker["id"])
        # A retired field may lose focus as another marker begins editing.
        # Its late editingFinished signal must never commit the new field.
        field.editingFinished.connect(lambda:self._finish_marker(True) if self._marker_field is field else None)
        field.installEventFilter(self)
        self._place_marker_editor()
        field.show()
        field.setFocus()
        field.selectAll()

    def eventFilter(self, obj, event):
        from PySide6.QtCore import QEvent
        if obj is self._marker_field and event.type()==QEvent.Type.KeyPress and event.key()==Qt.Key.Key_Escape:
            self._finish_marker(False)
            return True
        return super().eventFilter(obj,event)

    def _place_marker_editor(self):
        field = self._marker_field
        if not field:
            return
        marker = self.doc.lookup(field.property("markerId"))
        if not marker:
            self._finish_marker(False)
            return
        a,b = max(self.gutter,self.x(marker["start"])),min(self.width(),self.x(finish(marker)))
        markers=self.doc.data["markers"]
        i=markers.index(marker)
        space=self._marker_space(marker,markers[i+1] if i+1<len(markers) else None)
        if space:
            a,b=space.left()-3,space.right()+3
        else:
            width = min(84,self.width()-self.gutter)
            mid = clamp((a+b)/2,self.gutter+width/2,self.width()-width/2)
            a,b = mid-width/2+10,mid+width/2-10
        field.setGeometry(nearest(a+3),2,max(1,nearest(b-a-6)),14)

    def _finish_marker(self,save):
        field = self._marker_field
        if not field:
            return
        self._marker_field = None
        field.removeEventFilter(self)
        text = field.text()
        marker = self.doc.lookup(field.property("markerId"))
        field.hide()
        field.deleteLater()
        if save and marker and not self.doc.locked(marker) and display_name(marker)!=text:
            with self.doc.edit("重命名标记"):
                self.doc.update_marker(marker, text=text)
        self.update()

    @property
    def key_height(self):
        return nearest(84-8*self.compression)-self.ruler_height if self.keys_expanded and "key" in self.available() else 0

    def set_keys_expanded(self,expanded):
        from PySide6.QtCore import QSignalBlocker
        host=self.window()
        toggle=getattr(getattr(host,"inspector",None),"inputs",{}).get("key_track")
        if toggle and toggle.isChecked()!=bool(expanded):
            with QSignalBlocker(toggle):toggle.setChecked(bool(expanded))
        if self.keys_expanded==bool(expanded):return
        self.keys_expanded=bool(expanded)
        if not self.keys_expanded:
            from .keyboard_track import hide_actions
            hide_actions(self)
            if any(e.get("type")=="key" for e in self.doc.selected()):
                self.doc.choose()
                self.selected.emit()
        self._rows_changed()

    def save_track_preferences(self):
        if self._preferences is not None:
            self._preferences.update(self)

    def selection_changed(self):
        # EditorTimelineView.onChange(editorStore.selection) runs only on a
        # transition. Keep a manual fold or scroll made after the selection.
        if self.doc._gesture is not None:
            return
        item=self.doc.selection_focus() if self.doc.selection else None
        ident=item["id"] if item else None
        if ident==self._selected_lane_item:
            return
        self._selected_lane_item=ident
        self._show_lane_item=None
        if not item:
            return
        if item.get("type")=="screen_effects":
            self._show_lane_item=ident
            if (self.folded.intersection(("lens","effects")) or
                    set(self.doc.data["hidden"]).intersection(EFFECTS)):
                self.folded.difference_update(("lens","effects"))
                self.doc.track_visibility(EFFECTS)
                self._rows_changed()
        elif item.get("type")=="audio":
            self._show_lane_item=ident

    def _reveal_lower_lane(self,space):
        # EditorTimelineMediaDrop.revealLowerLane uses the laid-out lane, not
        # the previous frame's geometry. Include every packed row in its height.
        live=getattr(self.window(),"voiceover",None)
        lane=getattr(live,"lane",0) if getattr(live,"active",False) else None
        recording=lane is not None and self._recording_lane!=lane
        self._recording_lane=lane
        ident,self._show_lane_item=self._show_lane_item,None
        if ident is None and not recording:
            return
        top=0.
        for row in self._projected:
            if row.key=="key":
                continue
            if not row.collapsed and not row.packed:
                if ((recording and row.audio_lane==lane) or
                        (ident is not None and any(e["id"]==ident for e in row.entries))):
                    last=top+row.size*row.count
                    offset=clamp(min(top,max(self.scroll_y,last-space)),0.,self.max_y)
                    if abs(offset-self.scroll_y)>.5:
                        self.scroll_y=offset
                    return
            top+=row.size

    def _rows_changed(self,*,animate=False):
        self.save_track_preferences()
        host=self.window()
        if hasattr(host,"reflow") and not getattr(host,"_timeline_height",0):
            if animate and hasattr(host,"reflow_tracks"):
                host.reflow_tracks()
            else:
                host.reflow()
        self.update()

    def _toggle_folded(self, group):
        if self.drag:
            self.cancel_drag()
        self.folded.symmetric_difference_update({group})
        if group == "layers":
            self._all_layers = False
        self._rows_changed(animate=True)

    def set_group_hidden(self,key,hidden):
        if key=="key":
            return self.set_keys_expanded(not hidden)
        keys=GROUPS.get(key,(key,))
        if key in ("tilt","camera") and not hidden:
            self.extra.add(key)
        if self.drag:
            self.cancel_drag()
        if not hidden and key in MOTION+EFFECTS:
            self.folded.discard("lens")
        self.doc.track_visibility(keys,hidden=hidden)
        self._rows_changed(animate=True)

    def visibility_items(self):
        current=self.available()
        items=menu_rows(self)
        def unlock():
            self.doc.commit()
            self.doc.data["locks"].clear()
            self.selected.emit()
            self.update()
        locks=self.doc.data["locks"]
        show=bool(set(current).intersection(self.doc.data["hidden"]) or "tilt" not in current
                  or any(r.collapsed for r in self._layout_rows())
                  or "camera" not in current and any(c.get("camera") for c in self.doc.data["clips"])
                  or "key" in current and not self.keys_expanded)
        items.extend([None,("全部显示",self.show_all_tracks if show else None,"timeline.eye")])
        if locks:
            items.append((tr("全部解锁")+"\t"+str(len(locks)),unlock,"timeline.unlocked"))
        return items

    def track_menu(self,point=None):
        from .popover import EditorPopover
        from .timeline_panel import TrackManager
        if self._track_popover is not None:
            self._track_popover.close()
            return
        center=18+(self.ruler_height-18)/2
        width=48 if ink.language!="en" else 61
        anchor=QRectF(9,center-11,width,22)
        popup=EditorPopover(self,TrackManager(self),edge="leading",anchor_rect=anchor,animates_entrance=True)
        self._track_popover=popup
        def dismissed():
            self._track_popover=None
            self.update()
        popup.dismissed.connect(dismissed)
        popup.popup()
        self.update()
        return popup

    def _clear_lane_menu(self,row,point):
        entries=row.entries
        if row.key in ("screen","key") or row.collapsed and row.group!="effects" or row.more:
            return self.track_menu(point)
        ids={e["id"] for e in entries}
        def clear():
            current=[self.doc.lookup(item_id) for item_id in ids]
            if any(not e or self.doc.locked(e) for e in current):
                return
            name=row.label(TRACK_NAMES[row.key])[0]
            with self.doc.edit(tr("清空%@轨道").replace("%@",tr(name))):
                for collection in ("effects",*AUXILIARY):
                    if collection in self.doc.data:
                        self.doc.data[collection]=[e for e in self.doc.data[collection] if e["id"] not in ids]
            self.selected.emit()
            self.update()
        title=tr("删除此轨道上的全部内容（%lld）").replace("%lld",str(len(ids)))
        return menu(self,[(title,clear if entries and not any(self.doc.locked(e) for e in entries) else None)],point)

    def _lane_anchor(self,point):
        if point is None:
            return None
        local=self.mapFromGlobal(point)
        row=self._label_row(local)
        if row is None or row.label_y is None:
            return None
        return self.mapToGlobal(QPointF(self.gutter-25,row.label_y).toPoint())

    def _layer_menu(self,row,point):
        visual=[e for e in self.doc.data["effects"] if track(e) in VISUAL]
        levels=sorted({e.get("layer",0) for e in visual},reverse=True)
        if row.layer not in levels or len(levels)<2:
            self.set_group_hidden(row.key,True)
            return
        index=levels.index(row.layer)
        def switch(target):
            old,new=row.layer,levels[target]
            items=[e for e in visual if e.get("layer",0) in (old,new)]
            if any(self.doc.locked(e) for e in items):
                return
            with self.doc.edit("调整层级"):
                for e in items:
                    e["layer"]=new if e.get("layer",0)==old else old
            self.update()
        def action(target):
            if 0<=target<len(levels) and not any(self.doc.locked(e) for e in visual
                                                if e.get("layer",0) in (row.layer,levels[target])):
                return lambda:switch(target)
        together={track(e)=="text" for e in visual if e.get("layer",0)==row.layer}
        title="隐藏标题轨道" if row.key=="text" else "隐藏叠加轨道组"
        intro=[("标题与叠加会一起调整层级",None)] if len(together)>1 else []
        return menu(self,[*intro,("移到上一层（显示在前面）",action(index-1)),
                          ("移到下一层（显示在后面）",action(index+1)),None,
                          (title,lambda:self.set_group_hidden(row.key,True))],point,lane=self._lane_anchor(point))

    def audio_menu(self,key,point,entries=None):
        items=entries if entries is not None else [e for e in self.doc.data["effects"] if track(e)==key]
        is_muted=bool(items) and all(e.get("muted") for e in items)
        title="取消本轨所有片段的静音" if is_muted else "将本轨所有片段静音"
        def mute():
            current=[self.doc.lookup(e["id"]) for e in items]
            if all(e and not self.doc.locked(e) for e in current):
                with self.doc.edit(title):
                    for e in current:
                        e["muted"]=not is_muted
                self.update()
        enabled=bool(items) and not any(self.doc.locked(e) for e in items)
        return menu(self,[(title,mute if enabled else None),None,
                          ("隐藏音频轨道组",lambda:self.set_group_hidden(key,True))],point,lane=self._lane_anchor(point))

    def _toggle_row_lock(self,row):
        key=row.lock(self.doc)
        # EditorTimelineTrackVisibility.lockBinding commits the active
        # interaction, then toggles session state without editing the movie.
        self.doc.commit()
        locks=self.doc.data["locks"]
        if key in locks:
            locks.remove(key)
        else:
            locks.append(key)
        self.selected.emit()
        self.update()

    @property
    def ruler_height(self):
        return round(32-4*self.compression)+18

    @property
    def overview_height(self):
        return round(30-4*self.compression)

    def natural_tracks_height(self):
        return sum(height for key,height,*_ in self.row_data(natural=True))

    def _layout_rows(self,natural=False):
        available=self.available()
        if not self.keys_expanded and "key" in available:available.remove("key")
        reorder=self.primary_draft if isinstance(self.primary_draft,timeline_drop.Reorder) else None
        view=reorder.view if reorder and reorder.view and not natural else self.doc
        rows=lane_rows(view,available,self.folded,self._all_layers,
                       getattr(self.window(),"voiceover",None),self.compression,self.incoming)
        if self.sync_lane.active():
            index=next((i+1 for i,r in enumerate(rows) if r.key=="screen"),len(rows))
            rows.insert(index,Row("camera_sync",62,[]))
        # EditorTimelineTransportUtilities.resolvedTrackScale uses the
        # unrounded available space before each face is aligned to pixels.
        free=self.height()-self.ruler_height-self.overview_height
        if self.panel_extent is not None:
            t=self.compression
            content=self.panel_extent-(48-6*t)-1
            if nearest(content)==self.height():
                free=max(80.,content-(30-4*t))-(50-4*t)
        return fit_rows(rows,free,natural)

    def row_data(self, *, natural=False):
        return [row.values() for row in self._layout_rows(natural)]

    def rows(self):
        return [(k,h) for k,h,*_ in self.row_data()]

    def _row_at(self,pos):
        if not self.ruler_height<=pos.y()<self.height()-self.overview_height:
            return None
        return next((row for row,(_,r) in zip(self._projected,self.track_rects) if r.contains(pos)),None)

    def _label_row(self,pos):
        # EditorTimelineTrackVisibility.postLaneLabel uses laneHeight(lane)
        # for the entire packed lane. Only its first row owns controls.
        row=self._row_at(pos)
        if not row or not row.packed:
            return row
        i=next(i for i,r in enumerate(self._projected) if r is row)
        return self._projected[i-row.packed]

    def _group(self,p,row,bounds):
        # EditorTimelineToolsAndGroups.foldedTimeline and moreLayersTimeline.
        if row.more:
            p.setFont(font(12))
            p.setPen(QColor(ink.title if self.hover_lane=="more" else ink.mark))
            title=tr("还有 %lld 层 · 展开").replace("%lld",str(row.more))
            p.drawText(bounds.adjusted(self.left+8,0,-12,0),LEFT,title)
            return
        self._title(p,row.key,bounds.center().y(),row)
        p.save()
        p.setClipRect(bounds.adjusted(self.gutter,0,0,0),Qt.ClipOperation.IntersectClip)
        for e in row.items:
            a=self.x(e["start"])
            b=max(a+3,self.x(timeline_movement.end(e)))
            if b>=self.gutter and a<self.width():
                a=max(a,self.gutter-3)
                pill(p,QRectF(a,bounds.center().y()-3,min(self.width()+3,b)-a,6),tone(ink.body,.42),3)
        p.restore()

    def paintEvent(self, ev):
        p = QPainter(self)
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            self._paint(p)
        finally:
            p.end()

    def _samples_ready(self):
        self._scrub_surface = None
        self.update()

    def _track_surface(self, p):
        """Ruler and filmstrips stay still while the native playhead moves."""
        monitor = getattr(self.window(), "monitor", None)
        if (not (self._scrubbing or getattr(monitor, "scrubbing", False))
                or self.doc._gesture is not None or self.incoming.item is not None
                or self._marker_draft is not None or self.creation):
            self._scrub_surface = None
            return self._paint_tracks(p)
        dpr = self.devicePixelRatioF()
        key = (self.size(), dpr, self.doc.revision, tuple(self.doc.selection),
               self.zoom, self.scroll, self.scroll_y, self.compression, self.show_tracks,
               ink.dark, ink.language, self.hover_lane, self.hover_item,
               tuple(self.cache_ranges), tuple(self.cache_inflight), self.cache_writing,
               tuple(self.review_ranges), self.keys_expanded)
        if self._scrub_surface is None or self._scrub_surface[0] != key:
            surface = QPixmap(math.ceil(self.width()*dpr), math.ceil(self.height()*dpr))
            surface.setDevicePixelRatio(dpr)
            with QPainter(surface) as painter:
                painter.setRenderHints(p.renderHints())
                painter.setFont(p.font())
                bounds = self._paint_tracks(painter)
            self._scrub_surface = key, surface, bounds
        _, surface, bounds = self._scrub_surface
        p.drawPixmap(0, 0, surface)
        return bounds

    def _paint_tracks(self, p):
        self.gutter = ((146 if ink.language=="en" else
                       128 if any(k in self.available() and k not in self.doc.data["hidden"]
                                  for k in ("screen_effects","blur","camera_sync")) else 106)
                       if self.show_tracks else 52)
        self.scroll = clamp(self.scroll,0,max(0.,self.duration-self.visible))
        w,h = self.width(),self.height()
        p.fillRect(self.rect(),QColor(ink.sheet))
        self.slots.clear()
        self.track_rects.clear()
        self.sync_lane.reset_regions()
        self._projected = self._layout_rows()
        fixed_key=self._projected[0] if self._projected and self._projected[0].key=="key" else None
        height_key=self.key_height if fixed_key else 0
        total = sum(row.size for row in self._projected if row is not fixed_key)
        top = self.ruler_height+height_key
        bottom = h-self.overview_height
        space = max(1,bottom-top)
        self.max_y = max(0,total-space)
        self.scroll_y = clamp(self.scroll_y,0,self.max_y)
        self._reveal_lower_lane(space)
        self.incoming.reveal(space)
        gap=self.incoming.gap
        # EditorTimelineLaneLabel.timelineRowGrid uses each accumulated
        # fractional guide. Snap its two physical edges separately so a
        # 0.5-point separator only occupies pixels touched by the native row.
        density = p.device().devicePixelRatioF()
        def pixel(value):
            return nearest(value*density)/density
        y = 50.-4*self.compression+(fixed_key.size if fixed_key else 0.)-self.scroll_y
        p.save()
        p.setClipRect(QRectF(0,top,w,space))
        live = getattr(self.window(),"voiceover",None)
        selected = set(self.doc.selection)
        self._wave_band = any(has_audio(e) for e in self.doc.data["clips"])
        self._recording_names()
        for row in self._projected:
            if row is fixed_key:
                self.track_rects.append(("key",QRectF(0,self.ruler_height,w,height_key)))
                continue
            key,height,entries,idx,count=row.values()
            if key=="screen" and isinstance(self.primary_draft,timeline_drop.PrimaryDraft):
                entries=list(self.primary_draft.display(entries))
            row_top, row_bottom = pixel(y), pixel(y+height)
            bounds = QRectF(0,row_top,w,row_bottom-row_top)
            self.track_rects.append((key,bounds))
            if not idx and count>1 and y+height<top<=y+height*count:
                # The first subrow may scroll out while its label is visible.
                self._title(p,key,pixel(y+height*count/2),row)
            if y+height>=top and y<bottom:
                row_rect = QRectF(self.gutter,row_top,w-self.gutter,bounds.height())
                if key=="screen":
                    p.fillRect(row_rect,tone(ink.title,.026))
                guide=pixel(y+height-.5)
                rule=tone(ink.title,.085) if ink.dark else QColor("#E9E9EA")
                if row_bottom>guide:
                    p.fillRect(QRectF(0,guide,w,row_bottom-guide),rule)
                if row.more or row.collapsed:
                    self._group(p,row,bounds)
                    y+=height
                    continue
                if key!="screen" and any(entry["id"] in selected for entry in entries):
                    wash=tone(ink.title,.025) if ink.dark else QColor("#F6F6F7")
                    p.fillRect(QRectF(self.left,row_top,self.span,bounds.height()),wash)
                    if not ink.dark and row_bottom>guide:
                        p.fillRect(QRectF(self.left,guide,self.span,row_bottom-guide),QColor("#E4E4E5"))
                if not idx:
                    self._title(p,key,pixel(y+height*count/2),row)
                p.save()
                p.setClipRect(row_rect,Qt.ClipOperation.IntersectClip)
                if key=="camera_sync":
                    self.sync_lane.paint(p,row_rect)
                # TimelineTrackLocks changes editing permissions and the gutter
                # glyph only. The unmodified track artwork stays at full alpha.
                inset = 5 if key=="screen" else min(5,height/8)
                face_top,face_bottom = pixel(y+inset),pixel(y+height-inset)
                if row.recording and getattr(live,"active",False):
                    import speech
                    speech.paint_voiceover(p,self,row_rect,live)
                selected_faces = []
                for i,item in enumerate(entries):
                    if gap is None and (item["start"]>self.scroll+self.visible+20/self.pps or
                                        timeline_movement.end(item)<self.scroll-20/self.pps):
                        continue
                    minimum = {"screen":1., "zoom":14., "tilt":7., "camera":7.}.get(key,3.)
                    area = QRectF(self.x(item["start"]),face_top,max(minimum,timeline_movement.length(item)*self.pps),
                                  face_bottom-face_top)
                    self.slots.append((area,item))
                    if item.get("type") in timeline_movement.TYPES:
                        # SwiftUI rounds the visible plate, while its drag origin keeps subpixel timing.
                        area=QRectF(pixel(area.left()),area.top(),pixel(area.right())-pixel(area.left()),area.height())
                    if gap is None:
                        self._draw_item(p,track(item),item,i,area)
                        if item["id"] in selected:
                            selected_faces.append(area)
                    else:
                        # TimelineProjectedClip projects crossing filmstrips
                        # twice at their original scale, clipping each half.
                        for part,cut in gap.pieces(area,item["start"],timeline_movement.end(item),
                                                   key=="screen" or item.get("type")=="video"):
                            if not row_rect.intersects(cut if cut is not None else part):
                                continue
                            p.save()
                            if cut is not None:
                                p.setClipRect(cut,Qt.ClipOperation.IntersectClip)
                            self._draw_item(p,track(item),item,i,part)
                            if item["id"] in selected:
                                grips(p,part,key=="screen",key in ("screen","sticker"))
                            p.restore()
                for area in selected_faces:
                    grips(p,area,key=="screen",key in ("screen","sticker"))
                timeline_ranges.paint(self,p,row,row_rect,inset)
                p.restore()
            y += height
        p.restore()
        if fixed_key:
            from .keyboard_track import draw
            rect=self.track_rects[0][1]
            self._title(p,"key",rect.center().y(),fixed_key)
            draw(self,p,fixed_key,rect)
            divider=pixel(50.-4*self.compression+fixed_key.size-.5)
            if top>divider:
                p.fillRect(QRectF(0,divider,w,top-divider),tone(ink.title,.055))
        self._ruler(p)
        self._markers(p)
        if self.max_y>0:
            pos = space*self.scroll_y/total
            pill(p,QRectF(w-5,top+pos,4,max(12,space**2/total)),ink.dim,2)
        return top, bottom

    def _paint(self, p):
        w = self.width()
        top, bottom = self._track_surface(p)
        if self.hover_enabled and self.hover_x is not None and self.hover_x>=self.left and not self.drag:
            self._hover_guide(p,bottom)
        if self.snap_line is not None and self.drag:
            # EditorTimelineMagneticGuideOverlay and EditorSnapPulse.
            x = self.x(self.snap_line)
            if self.gutter <= x <= self.width():
                p.save()
                pen = QPen(tone(ink.action,.7),1.,Qt.PenStyle.CustomDashLine,Qt.PenCapStyle.FlatCap)
                pen.setDashPattern([3.,3.])
                p.setPen(pen)
                p.drawLine(QPointF(x,top),QPointF(x,bottom))
                progress = clamp(self._pulse.current, 0., 1.)
                radius = (5 + 9 * progress) / 2
                dot = QPointF(x,top+3)
                p.setPen(QPen(tone(ink.action,.6*(1-progress)),1.5))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawEllipse(dot,radius,radius)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(ink.action))
                p.drawEllipse(dot,3.,3.)
                p.restore()
        if self.drop_target is not None:
            timeline_drop.paint(self,p,self.drop_target)
        elif self.incoming.item is not None:
            self.incoming.paint(p,top,bottom)
        elif self.drag_line is not None:
            p.fillRect(QRectF(self.x(self.drag_line)-1,18,2,bottom-18),QColor(ink.action))
        head = self.x(self.doc.position)
        if self.gutter<=head<=w:
            # NativeTimelinePlayheadNSView and TimelinePlayheadGeometry. Keep
            # the 14x19 original layer separate from the variable-length line.
            center = 18+14.5
            p.fillRect(QRectF(head-1.75,center,3.5,bottom-center),tone(ink.sheet,.6))
            p.fillRect(QRectF(head-.75,center,1.5,bottom-center),QColor(ink.focus))
            emphasized = self.drag and self.drag[0]=="head"
            factor = 1.25 if emphasized else 1.
            rect = QRectF(head-7*factor,center-9.5*factor,14*factor,19*factor)
            color_artwork(p,"playhead.dark" if ink.dark else "playhead.light",rect,14)

        if self.select_box:
            p.fillRect(self.select_box,tone(ink.action,.12))
            stroke(p,ink.action)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(self.select_box)
        self._overview(p)
        if hasattr(self, "_agent_feedback"):
            self._agent_feedback.paint(p)

    def _hover_guide(self,p,bottom):
        # NativeTimelineHoverGuideNSView.updatePosition: floor the clock,
        # clamp the capsule to the visible media, keep the dashed guide at x.
        p.save()
        x=clamp(self.hover_x,self.left,self.x(self.duration))
        ink_color="#FFFFFF" if ink.dark else "#000000"
        guide=QPen(tone(ink_color,.34),1.)
        guide.setDashPattern([3.,4.])
        guide.setCapStyle(Qt.PenCapStyle.FlatCap)
        p.setPen(guide)
        p.drawLine(QPointF(x,0),QPointF(x,bottom))
        a=max(self.gutter,self.x(0))+3
        b=max(a,min(self.width(),self.x(self.duration))-65)
        badge=QRectF(clamp(x-31,a,b),self.ruler_height-22,62,18)
        pill(p,badge,ink.raised,9)
        rim(p,badge,9,tone(ink_color,.18),.75)
        value=max(0,math.floor(self.at(x)*100))
        p.setPen(tone(ink_color,.92))
        p.setFont(label_font(p,9,digits=True))
        p.drawText(badge,CENTER,f"{value//6000}:{value//100%60:02d}.{value%100:02d}")
        p.restore()

    def _marker_space(self,marker,following=None):
        left = max(self.gutter,self.x(marker["start"])) + 3.
        right = min(self.width(),self.x(finish(marker))) - 3.
        if following:
            right = min(right,self.x(following["start"])-10.)
        return QRectF(left,2,right-left,14) if right-left>=24 else None

    def _markers(self,p):
        self._place_marker_editor()
        if "marker" in self.doc.data["hidden"]:
            return
        p.save()
        p.setClipRect(QRectF(self.gutter,0,self.width()-self.gutter,18))
        p.setFont(font(11))
        # NativeEditorTimelineScrollView.MarkerButton. A moving range sits
        # above the other markers, without consuming their caption space.
        draft = self._marker_draft
        markers = self.doc.data["markers"]
        if draft:
            markers = [e for e in markers if e["id"]!=draft["id"]]+[draft]
        for i,marker in enumerate(markers):
            x=self.x(marker["start"])
            end=self.x(finish(marker))
            if end<self.gutter-9 or x>self.width()+9:
                continue
            self.slots.append((QRectF(x-9,0,end-x+18,18),marker))
            renaming = self._marker_field and marker["id"]==self._marker_field.property("markerId")
            dragging = draft is marker
            selected = marker["id"] in self.doc.selection or renaming or dragging
            active = selected or (self._marker_alt and self.hover_item==marker["id"])
            if active and self._marker_alt and not dragging and end==x and self.hover_item==marker["id"]:
                x -= 2.75
                end += 2.75
            p.setOpacity(.55 if self.doc.locked(marker) else 1.)
            color=QColor(ink.focus if active else ink.mark)
            path=QPainterPath()
            if end>x:
                rect=QRectF(x,2,end-x,14).intersected(QRectF(self.gutter,0,self.width()-self.gutter,18))
                if dragging:
                    p.fillRect(rect,QColor(ink.sheet))
                p.fillRect(rect,tone(ink.action,.12) if active else tone(ink.title,.07))
                for tip,side in ((x,-1),(end,1)):
                    if not self.gutter-4<=tip<=self.width()+4:
                        continue
                    outer=tip+4*side
                    path.moveTo(tip,2)
                    path.lineTo(outer-3*side,2)
                    path.quadTo(outer,2,outer,5)
                    path.lineTo(outer,13)
                    path.lineTo(tip,16)
                    path.closeSubpath()
                next_mark=markers[i+1] if i+1<len(markers) and markers[i+1] is not draft else None
                space=self._marker_space(marker,next_mark)
                if space and not renaming:
                    p.setPen(QColor(ink.focus if active else ink.body))
                    text=p.fontMetrics().elidedText(display_name(marker),Qt.TextElideMode.ElideRight,int(space.width()-4))
                    p.drawText(space,CENTER,text)
            else:
                path.moveTo(x,15)
                path.lineTo(x-4,12)
                path.lineTo(x-4,6)
                path.quadTo(x-4,3,x-1,3)
                path.lineTo(x+1,3)
                path.quadTo(x+4,3,x+4,6)
                path.lineTo(x+4,12)
                path.closeSubpath()
            if selected:
                p.fillPath(path,color)
            else:
                p.strokePath(path,QPen(color,1.2,Qt.PenStyle.SolidLine,Qt.PenCapStyle.RoundCap,Qt.PenJoinStyle.RoundJoin))
        p.restore()

    def _ruler_time(self,x,ev):
        t=self.snap(self.at(x),ev)
        return t if self.snap_line is not None else self._frame_time(t)

    def _frame_time(self,t):
        return frame_time(self.doc.data,t,self.doc.position)

    def _marker_gesture(self,pos,ev,ended):
        # EditorTimelineMarkerEditing.handleMarkerPointer. The draft stays
        # transient. Committing the range or its new position is one undo.
        _,item_id,origin,alt = self.drag
        marker = self.doc.lookup(item_id)
        if not marker or self.doc.locked(marker):
            return
        a,b = marker["start"],finish(marker)
        duration = self.doc.duration
        dx=pos.x()-origin.x()
        if self._marker_draft is None and math.hypot(dx,pos.y()-origin.y())<=3:
            if not ended:
                return
            if not alt:
                self.seek.emit(a)
                if self.x(a)<self.gutter+24 or self.x(a)>self.width()-24:
                    self.scroll=clamp(a-.4*self.visible,0.,self.duration-self.visible)
                return
            if b>a:
                return
            stretch=True
            length=min(2.,duration)
            if duration-a>=length or duration-a>=a:
                b=min(duration,a+length)
            else:
                a=max(0.,a-length)
        else:
            left,right = origin.x()-self.x(a),self.x(b)-origin.x()
            inner=min(6.,(b-a)*self.pps/3)
            stretch=alt or (b>a and (-6<=left<=inner or -6<=right<=inner))
            span=b-a
            leading=stretch and abs(left)<abs(right)
            edge=a if leading or not stretch else b
            proposed=clamp(edge+dx/self.pps,0.,duration)
            t=self.snap(proposed,ev,item_id,keep_alt=alt,offsets=(0.,) if stretch else (0.,span))
            if ended and self.snap_line is None:
                t=self._frame_time(t)
            if stretch:
                a,b=sorted((b if leading else a,t))
            else:
                a=clamp(t,0.,duration-span)
                b=a+span
            if self.snap_line not in (a,b):
                self.snap_line=None
        length=b-a
        if ended:
            self._marker_draft=None
            if stretch and length<.5/frame_rate(self.doc.data,self.doc.position):
                length=0.
            with self.doc.edit("调整标记范围" if stretch else "移动录制标记"):
                self.doc.update_marker(marker, start=a, duration=length if stretch else None)
                self.doc.choose(marker)
        else:
            self._marker_draft={**marker,"start":a,"duration":length}

    def _ruler(self,p):
        height = self.ruler_height
        p.save()
        p.setClipRect(QRectF(self.gutter,18,self.width()-self.gutter,height-18))
        for item in self.doc.selected():
            a,b = max(self.gutter,self.x(item["start"])),min(self.width(),self.x(timeline_movement.end(item)))
            if b>a:
                pill(p,QRectF(a,height-2.5,max(2,b-a),2.5),ink.focus,1.25)
        p.setFont(label_font(p,10.5,digits=True))
        p.setPen(QColor(ink.mark))
        levels = ruler_layers(self.duration,self.span*self.zoom)
        active = max(levels,key=lambda level:level[1])[0]
        for step,opacity in levels:
            for t,major in ticks(step,self.duration,self.scroll-96/self.pps,
                                 self.scroll+self.visible+80/self.pps):
                x = self.x(t)
                if major and step==active:
                    text = ruler_label(t)
                    left = x+11
                    if self.x(self.duration)-left < 80:
                        left = min(left,self.x(self.duration)-11-p.fontMetrics().horizontalAdvance(text))
                    density=p.device().devicePixelRatioF()
                    origin=nearest(max(self.x(0),left+.5)*density)/density
                    p.drawText(QRectF(origin,26,90,16),LEFT,text)
                if self.gutter-1<=x<min(self.width(),self.x(self.duration)):
                    rect = QRectF(x,height-(10 if major else 6),1,8 if major else 4)
                    p.fillRect(rect,tone(ink.title,(.20 if major else .09)*opacity))
        # EditorTimelinePreview.TimelinePreviewStrip. System greens measured
        # on the original light and dark preview-done panels.
        p.setPen(Qt.PenStyle.NoPen)
        writing = [self.cache_writing] if self.cache_writing else ()
        for ranges,color in ((self.cache_ranges,"#30D158" if ink.dark else "#34C759"),
                             (self.cache_inflight,tone(ink.action,.4)),(writing,ink.action)):
            p.setBrush(QColor(color))
            for a,b in ranges:
                x = max(self.gutter,self.x(a))
                right = min(self.width(),self.x(b))
                if right>x:
                    p.drawRoundedRect(QRectF(x,height-5,right-x,2),1,1)
        for a,b in self.review_ranges:
            x = max(self.gutter,self.x(a))
            if self.x(b)>x:
                p.fillRect(QRectF(x,height-5,min(self.width(),self.x(b))-x,2),QColor(ink.focus))
        p.restore()
        center = 18+(height-18)/2
        def header_icon(rect,control,name):
            hot=min(1.,max(0.,self._header_hot[control].current))
            opened=control=="tracks" and self._track_popover is not None
            if opened or hot:
                pill(p,rect.adjusted(-4,-4,4,4),tone("#FFFFFF" if ink.dark else "#000000",
                                                       .1 if opened else .07*hot),9)
            tint=1. if opened else hot
            a,b=QColor(ink.mark),QColor(ink.title)
            color=QColor(*(round(u+(v-u)*tint) for u,v in zip(a.getRgb(),b.getRgb())))
            glyph(p,name,rect,color)
        if self.show_tracks:
            header_icon(QRectF(12.5,center-7,14,14),"tracks","timeline.stack")
            p.setFont(label_font(p,11.5))
            p.setPen(QColor(ink.secondary))
            p.drawText(QRectF(34,18,self.gutter-62,height-18),LEFT,tr("轨道"))
        header_icon(QRectF(self.gutter-24 if self.show_tracks else (self.gutter+2.5)/2-7,center-7,14,14),
                    "fold","timeline.left" if self.show_tracks else "timeline.right")

    def _title(self,p,key,cy,row):
        row.label_y=cy
        text,name = row.label(TRACK_NAMES[key])
        locked = row.lock(self.doc) in self.doc.data["locks"]
        hovered = self.hover_lane==self._lane_identity(row)
        if row.group:
            glyph(p,"timeline.right" if row.collapsed else "timeline.down",QRectF(2,cy-5,10,10),
                  ink.title if hovered else ink.mark)
        glyph(p,"timeline.locked" if locked and not self.show_tracks else name,
              QRectF(12 if self.show_tracks else 18.5,cy-7.5,15,15),ink.focus if locked and not self.show_tracks else ink.body)
        if not self.show_tracks:
            return
        text=tr(text)
        maximum=self.gutter-(34 if key=="camera_sync" else 53 if row.collapsed else 78)
        p.setFont(label_font(p,11.5,bold=key=="screen"))
        if p.fontMetrics().horizontalAdvance(text)>maximum:
            p.setFont(label_font(p,10.,bold=key=="screen"))
        p.setPen(QColor(ink.title))
        p.drawText(QRectF(31,cy-11,maximum,22),LEFT,p.fontMetrics().elidedText(text,Qt.TextElideMode.ElideRight,maximum))
        if key=="camera_sync":
            return
        if row.collapsed:
            p.setPen(QColor(ink.mark))
            p.drawText(QRectF(self.gutter-24,cy-10,20,20),CENTER,str(len(row.entries)))
            return
        if key!="key":
            lock_ink = QColor(ink.focus if locked else ink.secondary)
            if not locked:
                lock_ink.setAlphaF(1. if hovered else .74)
            glyph(p,"timeline.locked" if locked else "timeline.unlocked",QRectF(self.gutter-42,cy-7,14,14),lock_ink)
        state = "eyeOff" if key=="screen" and self.show_wave else "eye"
        if key in AUDIO_LANES:
            state = "mute" if row.entries and all(e.get("muted") for e in row.entries) else "sound"
        glyph(p,"timeline."+state,QRectF(self.gutter-22.5,cy-7.5,15,15),ink.secondary)
        # EditorTimelineLaneLabel uses a separate 20 x 22 toolbar button
        # for each action, including in a lane with multiple packed rows.
        for action,x in (("lock",self.gutter-45),("eye",self.gutter-25)):
            control=self._lane_control(action,row)
            hover=self._lane_hot.get(control)
            if not hover:
                continue
            pressed=self._lane_pressed==control==self._lane_button
            opacity=.12 if pressed else .07*clamp(hover.current,0.,1.)
            pill(p,QRectF(x,cy-11,20,22),tone("#FFFFFF" if ink.dark else "#000000",opacity),9)

    def _draw_item(self,p,key,e,i,frame):
        selected = e["id"] in self.doc.selection
        bounds = QRectF(self.gutter,frame.top(),self.width()-self.gutter,frame.height())
        view = frame.intersected(bounds)
        if view.isEmpty():
            return
        # QPainter's raster coordinates are bounded. Clip the fill a corner
        # beyond either edge, without changing source sampling or hit geometry.
        area = face(frame)
        path = rounded_path(area.intersected(bounds.adjusted(-8,0,8,0)),CORNER)
        p.save()
        p.setClipPath(path,Qt.ClipOperation.IntersectClip)
        film = key=="sticker" and (e.get("path") or (e.get("design") or {}).get("motion"))
        p.fillPath(path,QColor(ink.action) if selected and not film else plate_color(key))
        if key=="screen":
            # EditorTimelinePrimaryTrack.swift:105-125. The film is under
            # EditorSwapTiming.crossfade. The independent band uses fade.
            fade=clamp(self._film_fade.current,0.,1.)
            if fade<1.:
                p.save()
                p.setOpacity(p.opacity()*(1.-fade))
                if not e.get("path"):
                    p.fillPath(path,QColor("#000000"))
                else:
                    density = p.device().devicePixelRatioF()
                    length = area.height()*(1-WAVE_BAND if self._wave_band else 1.)
                    film_h = max(1.,nearest(length*density)/density)
                    tile = QRectF(area.x(),area.y(),area.width(),film_h)
                    # TimelineFilmView.drawFilm uses equal-width cells for
                    # inserted media, including baked stills on the main lane.
                    self._frames(p,e,tile,inserted=bool(e.get("inserted_id")
                                 or e.get("inserted_image") or e.get("freeze_baked")))
                    if self._wave_band:
                        p.fillRect(QRectF(area.x(),area.top()+film_h,area.width(),1/density),tone(ink.title,.10))
                p.restore()
            if self.show_wave or self._wave_band:
                self._wave(p,e,frame,selected,self._wave_expansion.current)
            if fade>0 and not self._wave_band:
                p.save()
                p.setOpacity(p.opacity()*fade)
                color = ink.inverse if selected else ink.secondary
                p.setFont(label_font(p,12))
                text = tr("没有声音")
                x = frame.center().x()-(p.fontMetrics().horizontalAdvance(text)+17)/2
                glyph(p,"timeline.wave",QRectF(x,frame.center().y()-6,12,12),color)
                p.setPen(QColor(color))
                p.drawText(QRectF(x+17,frame.top(),frame.width(),frame.height()),LEFT,text)
                p.restore()
            self._badges(p,e,i,frame,view)
        elif e.get("type") in timeline_movement.TYPES:
            timeline_movement.paint(p,e,i,frame,view,selected,self.hover_item==e["id"])
        elif key in AUDIO_LANES:
            # TimelineSoundBand reserves the title region only on wide clips.
            r = frame.adjusted(1,16 if frame.width()>=48 else 0,-1,-2)
            sound = audio_clip_path(self.samples,e,r,view)
            if not sound.isEmpty():
                p.fillPath(sound,QColor(ink.inverse if selected else ink.secondary))
            if view.width()>=48:
                from .media_catalog import clip_name
                title = clip_name(self.doc.data,e)
                p.setFont(label_font(p,10.5))
                p.setPen(QColor(ink.inverse if selected else ink.title))
                bar = QRectF(view.left()+10,view.top(),view.width()-20,16)
                p.drawText(bar,LEFT,p.fontMetrics().elidedText(title,Qt.TextElideMode.ElideRight,int(bar.width())))
        elif film and view.width()>=14:
            self._frames(p,e,area,inserted=True)
            self._film_badges(p,e,view)
        else:
            self._post_label(p,key,e,view,selected)
        hot=None if selected else self._clip_hot.get(e["id"])
        if hot:
            p.fillPath(path,tone("#FFFFFF" if key=="screen" or ink.dark else "#000000",
                                 .065*clamp(hot.current,0.,1.)))
        p.restore()
        if hot:
            # EditorTimelineClipSelectionChrome draws only the two inside
            # trim handles on hover. The film outline belongs to selection.
            p.save()
            p.setOpacity(p.opacity()*.72*clamp(hot.current,0.,1.))
            grips(p,frame,key=="screen",key in ("screen","sticker"),hovered=True)
            p.restore()

    def _film_badges(self,p,item,view):
        # EditorTimelineOverlayTracks.filmBadge and TimelineFilmBadge.
        if view.width()<58:
            return
        from .timeline_transfer import source_title
        p.setFont(label_font(p,10.5,bold=True,digits=True))
        y=view.top()+min(6,max(0,(view.height()-18)/2))
        def badge(text,left,width):
            box=QRectF(left,y,width,18)
            pill(p,box,tone("#000000",.55),5)
            p.setPen(QColor("#FFFFFF"))
            p.drawText(box,CENTER,text)
        duration=duration_label(item["duration"])
        width=p.fontMetrics().horizontalAdvance(duration)+10
        badge(duration,view.right()-6-width,width)
        if view.width()>=116:
            text=source_title(self.doc.data,item)
            size=int(view.width()-22-max(52,width))
            text=p.fontMetrics().elidedText(text,Qt.TextElideMode.ElideRight,size)
            badge(text,view.left()+6,p.fontMetrics().horizontalAdvance(text)+10)

    def _post_label(self,p,key,e,view,selected):
        if key=="screen_effects":
            text=timeline_ranges.display_name(e)
        elif e.get("type") in ("audio","image","video","motion","text","blur","spotlight"):
            from .media_catalog import clip_name
            text=clip_name(self.doc.data,e)
        else:
            text = e.get("text") or e.get("name") or (
                Path(e["path"]).name if e.get("path") else tr(EFFECT_NAMES.get(e["type"],e["type"])))
        color = ink.inverse if selected else ink.title
        mid = view.center()
        symbol = TRACK_NAMES[key][1]
        p.setPen(QColor(color))
        if view.width()>=42:
            indent = 11 if selected else 10
            if key!="subtitle" and view.width()>=(60 if key=="text" else 96):
                glyph(p,symbol,QRectF(view.left()+indent,mid.y()-6.5,13,13),color)
                indent += 18
            p.setFont(label_font(p,11.5))
            density=p.device().devicePixelRatioF()
            offset=nearest((view.left()+indent)*density)/density-view.left()
            box = view.adjusted(offset,0,-10,0)
            if box.width()>0:
                p.drawText(box,LEFT,p.fontMetrics().elidedText(text,Qt.TextElideMode.ElideRight,int(box.width())))
        elif view.width()>=16:
            if key=="subtitle":
                p.setFont(label_font(p,11))
                p.drawText(view,CENTER,text[:1])
            else:
                glyph(p,symbol,QRectF(mid.x()-6,mid.y()-6,12,12),color)
        else:
            pill(p,QRectF(mid.x()-.875,mid.y()-5,1.75,10),ink.inverse if selected else tone(ink.body,.52),.875)

    def _recording_names(self):
        # RecordingSourcePresentation and RecordingDesign.sourceColors.
        from .storage import PRIMARY
        sources=[r for r in self.doc.data.get("recordings",()) if r.get("id") and r["id"]!=PRIMARY]
        palette=(ink.action,ink.secondary,ink.title)
        self._source_names={r["id"]:(r.get("name","—"),palette[max(0,r.get("color_index",i) or 0)%3])
                            for i,r in enumerate(sources)}
        self._source_ordinals={}
        counts={}
        if self._source_names:
            for clip in self.doc.data["clips"]:
                key=clip.get("source_id")
                if key in self._source_names and not clip.get("inserted_id"):
                    counts[key]=counts.get(key,0)+1
                    self._source_ordinals[clip["id"]]=counts[key]

    def _badges(self,p,e,index,frame,view):
        # TimelineFilmBadge uses independent thresholds. The name follows
        # the viewport when scrolling, the duration stays at the true cut.
        if frame.width()<58:
            return
        y = frame.top()+6
        p.setFont(label_font(p,11,bold=True,digits=True))
        duration = duration_label(e["duration"])
        duration_width = p.fontMetrics().horizontalAdvance(duration)+10
        if frame.right()<=self.width()+70:
            r = QRectF(frame.right()-6-duration_width,y,duration_width,18)
            fade = self._film_fade.current
            pill(p,r,_crossfade(tone("#000000",.55),ink.raised,fade),5)
            p.setPen(_crossfade("#FFFFFF",ink.secondary,fade))
            p.drawText(r,CENTER,duration)
        if self.show_wave or frame.right()-view.left()<116:
            return
        freeze = e.get("speed")==0 and not e.get("inserted_image")
        tint = None
        if not e.get("path"):
            name = tr("黑场")
        elif freeze:
            name = tr("定格")
        elif e["id"] in self._source_ordinals:
            title,tint=self._source_names[e["source_id"]]
            name=tr("%@ · 第 %ld 段").replace("%@",title).replace("%ld",str(self._source_ordinals[e["id"]]))
        elif e.get("title_scene_id"):
            from .title_design import label_for
            name = label_for(e)
        elif e.get("inserted_name"):
            name = e["inserted_name"]
        elif e.get("name"):
            name = e["name"]
        elif len(self.doc.data["clips"])==1:
            name = tr("屏幕录制")
        else:
            name = tr("第 %lld 段").replace("%lld",str(index+1))
        p.setFont(label_font(p,11))
        leading = view.left()+6
        mark = bool(freeze or tint) and frame.right()-view.left()>=146
        indent = (35 if tint else 23) if mark else 6
        ideal = math.ceil(QFontMetricsF(p.font()).horizontalAdvance(name))
        width = min(ideal+indent+6,
                    frame.right()-leading-max(64,duration_width+12))
        tag = QRectF(leading,y,width,18)
        pill(p,tag,tone("#000000",.55),5)
        if mark:
            glyph(p,"timeline.freezeFrame" if freeze else "timeline.video",QRectF(leading+6,y+3,12,12),"#FFFFFF")
            if tint:
                pill(p,QRectF(leading+indent-12,y+5.5,7,7),tint,3.5)
        p.setPen(QColor("#FFFFFF"))
        available=max(0,int(width-indent-6))
        caption=name if ideal<=available else p.fontMetrics().elidedText(name,Qt.TextElideMode.ElideRight,available)
        p.drawText(tag.adjusted(indent,0,-6,0),LEFT,caption)

    def _frames(self,p,e,r,inserted=False):
        project = self.doc.data
        aspect = e.get("source_width",project.get("width",16))/max(1,e.get("source_height",project.get("height",9)))
        if not math.isfinite(aspect) or aspect<=0:
            aspect = 16/9
        density = p.device().devicePixelRatioF()
        duration = e["duration"]*e.get("speed",1.)
        poster = None
        if inserted and (e.get("design") or {}).get("motion"):
            from engine.ink import thumbnail
            poster = thumbnail(e["design"],e["w"],max(1,round(r.height()*2*density)))
            if poster.isNull():
                return
            aspect = poster.width()/poster.height()
        fallback = None
        for offset,size,t in film_tiles(r.width(),r.height(),aspect,e.get("in",0.),duration,
                                        self.gutter-r.x(),self.width()-r.x(),inserted):
            left = nearest((r.x()+offset)*density)/density
            right = nearest((r.x()+offset+size)*density)/density
            box = QRectF(left,nearest(r.top()*density)/density,max(1/density,right-left),r.height())
            image = poster if poster is not None else cached_frame(self.samples,e["path"],t,inserted)
            if image is None and getattr(self.samples,"waiting",None):
                if fallback is None:
                    fallback=filmstrip_neighbors(self.samples,e["path"],e.get("in",0.),duration,inserted)
                image=fallback(t)
            if image is None or image.isNull():
                continue
            # resizeAspectFill on the final partial tile crops horizontally.
            factor = min(image.width()/box.width(),image.height()/box.height())
            w,h = box.width()*factor,box.height()*factor
            source = QRectF((image.width()-w)/2,(image.height()-h)/2,w,h)
            p.drawImage(box,image,source)

    def _wave(self,p,e,r,selected,expanded):
        view = r.intersected(QRectF(self.gutter,r.y(),self.width()-self.gutter,r.height()))
        if view.isEmpty():
            return
        count = min(max(math.ceil(view.width()/2),2),4096)
        samples = envelope(self.doc.data,e,self.samples,(view.left()-r.left())/self.pps,
                           (view.right()-r.left())/self.pps,count)
        path = wave_path(samples,view,expanded)
        if not path.isEmpty():
            p.fillPath(path,QColor(ink.inverse if selected else ink.secondary))

    def overview(self):
        return Overview.layout(self.left,self.height()-self.overview_height,self.span,self.overview_height,
                               self.zoom,self.scroll/self.duration)

    def _overview_paths(self,rail):
        # EditorTimelineDerivedPresentationCache.overviewMarkers reads the
        # committed edit, including hidden rows. One nonzero path per hue
        # prevents overlapping clips on the same lane darkening each other.
        gesture=self.doc._gesture
        data=gesture[1][0] if gesture else self.doc.data
        stamp=(id(data),self.doc.revision,rail.getRect(),self.duration)
        if self._overview_marks and self._overview_marks[0]==stamp:
            return self._overview_marks[1]
        paths={}
        bands={"screen":("primary",5),"subtitle":("subtitle",1),"video":("overlay",3),
               "motion":("animation",3),"text":("picture",3),"image":("picture",3),
               "zoom":("zoom",10),"tilt":("motion3D",10),"camera_motion":("cameraMotion",10),
               "screen_effects":("screenEffect",10),"blur":("region",10),"spotlight":("region",10)}
        for family in ("clips","effects",*AUXILIARY):
            for entry in data.get(family,()):
                kind=entry.get("type","screen")
                if kind=="audio":
                    hue,y=("soundEffect" if track(entry)=="sound" else "audio"),12
                elif kind in bands:
                    hue,y=bands[kind]
                else:
                    continue
                start,end=entry["start"],timeline_movement.end(entry)
                if start>=self.duration or end<=start or end<=0:
                    continue
                if hue not in paths:
                    path=paths[hue]=QPainterPath()
                    path.setFillRule(Qt.FillRule.WindingFill)
                scale=rail.width()/self.duration
                x=max(0.,start)*scale
                length=min(self.duration,end)*scale-x
                width=max(1.,length-(1.75 if hue=="primary" else .75))
                height=rail.height()*(4. if hue=="primary" else 1.5)/15.
                paths[hue].addRect(QRectF(rail.left()+x,rail.top()+rail.height()*y/15.,width,height))
        self._overview_marks=(stamp,paths)
        return paths

    def _overview(self,p):
        p.save()
        top = self.height()-self.overview_height
        p.setFont(label_font(p,11,digits=self.zoom>=1.005))
        p.setPen(QColor(ink.mark))
        digits = 2 if self.zoom<10 else 1
        value = tr("全览") if self.zoom<1.005 else f"{self.zoom:.{digits}f}".rstrip("0").rstrip(".")+"×"
        p.drawText(QRectF(12 if self.show_tracks else 4,top,self.gutter-6,self.overview_height),LEFT,value)
        overview = self.overview()
        rail,thumb = overview.rail,overview.thumb
        chrome = "#FFFFFF" if ink.dark else "#000000"
        active = self.drag and self.drag[0].startswith("overview")
        hover = self.hover_overview
        shape = rounded_path(rail,4)
        p.fillPath(shape,tone(chrome,.065 if hover else .035))
        p.save()
        p.setClipPath(shape,Qt.ClipOperation.IntersectClip)
        scale = self.span/self.duration
        for hue,path in self._overview_paths(rail).items():
            p.fillPath(path,tone(ink.body,.40 if hue=="primary" else .52))
        for left,right in ((rail.left(),thumb.left()),(thumb.right(),rail.right())):
            if right>left:
                p.fillRect(QRectF(left,rail.top(),right-left,rail.height()),tone(chrome,.075))
        p.restore()
        if active or hover:
            pill(p,thumb,tone(chrome,.05 if active else .025),4)
        rim(p,thumb,4,tone(chrome,.52 if active else .42 if hover else .35),1.)
        if overview.fraction <= .9999 or hover:
            for edge in (thumb.left(),thumb.right()-8):
                pill(p,QRectF(edge,thumb.top(),8,thumb.height()),tone(chrome,.38 if hover else .24),3)
                pill(p,QRectF(edge+3.25,thumb.center().y()-3.5,1.5,7),tone("#FFFFFF",.94),.75)
        start = top if self.span*(self.zoom-1)<=.5 else rail.top()-2
        p.fillRect(QRectF(self.left+self.doc.position*scale-.75,start,1.5,rail.bottom()+2-start),
                   QColor(ink.focus))
        p.restore()

    def _cut_cursor(self):
        # EditorTimelineTrackHues.EditorTimelineScissorsCursor composites
        # the app's original 16pt symbol into a 22pt cursor at each scale.
        scale = self.devicePixelRatioF()
        if self._scissors and self._scissors[0]==(ink.dark,scale):
            return self._scissors[1]
        bitmap = QPixmap(nearest(22*scale),nearest(22*scale))
        bitmap.setDevicePixelRatio(scale)
        bitmap.fill(Qt.GlobalColor.transparent)
        painter=QPainter(bitmap)
        try:
            for dx,dy in [(-1,0),(1,0),(0,-1),(0,1),(0,0)]:
                glyph(painter,"scissors",QRectF(3+dx,3+dy,16,16),ink.action if dx==dy==0 else "#FFFFFF")
        finally:
            painter.end()
        self._scissors=((ink.dark,scale),QCursor(bitmap,11,11))
        return self._scissors[1]

    def hit(self,point):
        if point.x()<self.gutter or point.y()>=self.height()-self.overview_height:
            return None,None
        if point.y()<18:
            # Keep the nearest actual handle reachable through another
            # marker's band. Equal distances preserve front-to-back order.
            best=(None,None)
            distance=math.inf
            for r,e in reversed(self.slots):
                if e.get("type")!="marker" or not r.contains(point):
                    continue
                delta=min(abs(r.left()+9-point.x()),abs(r.right()-9-point.x()))
                if best[1] is None or delta<=9 and delta<distance:
                    distance=delta
                    best=(r,e)
            return best
        if point.y()>=self.ruler_height:
            key_row=self.keys_expanded and point.y()<self.ruler_height+self.key_height
            for r,e in reversed(self.slots):
                if (e.get("type")=="key")!=key_row:continue
                if e.get("type")!="marker" and r.adjusted(-.45,-2,.45,2).contains(point):
                    return r,e
        return None,None

    def _outside_grip(self,point):
        if not self.ruler_height<=point.y()<self.height()-self.overview_height:
            return None,None
        # EditorKeyboardTimeline.grip exposes outside handles while the
        # short hint is hovered, before it has been selected.
        selected=self.doc.selection[0] if len(self.doc.selection)==1 else None
        hovered=self.hover_item if self.keys_expanded and point.y()<self.ruler_height+self.key_height else None
        if selected is None and hovered is None:
            return None,None
        for r,e in reversed(self.slots):
            if e["id"]!=selected and not (e["id"]==hovered and e.get("type")=="key"):
                continue
            if r.width()>=36 or track(e)=="marker" or self.doc.locked(e):
                continue
            height=min(r.height()*.75,30 if track(e)=="screen" else 22)
            if abs(point.y()-r.center().y())<=height/2:
                if r.left()-7<=point.x()<r.left() or r.right()<point.x()<=r.right()+7:
                    return r,e
        return None,None

    def _edge(self,item,rect,x):
        if not item or item["duration"]<=0:
            return None
        w=rect.width()
        if x<rect.left() or x>rect.right():
            return "left" if x<rect.left() else "right"
        if track(item)=="screen":
            zone=min(12.,w/3.)
        elif track(item)=="key":
            if w<36:return None
            zone=9.
        elif item.get("type") in timeline_movement.TYPES:
            if item["id"] not in self.doc.selection and item["id"]!=self.hover_item:
                return None
            zone=min(9.,w*.35)
        else:
            zone=clamp(w*.14,5.,8.)
            if w<2*zone+12:
                return None
        if x-rect.left()<=zone:
            return "left"
        if rect.right()-x<=zone:
            return "right"
        return None

    def _seam(self,item,x,edge,allow_click):
        # A click at a seam restores a source gap or merges contiguous
        # segments. Both sides of the 2pt seam trim the preceding tail.
        clips=self.doc.data["clips"]
        index=clips.index(item)+(1 if edge=="right" else 0)
        if not 0<index<len(clips):
            return item,edge
        left,right=clips[index-1:index+1]
        delta=abs(self.x(right["start"])-x)
        if delta<=4 and allow_click:
            self._junction=(left["id"],right["id"])
        radius=min(2,min(left["duration"],right["duration"])*self.pps/3)
        return (left,"right") if delta<=radius else (item,edge)

    def _resolve_junction(self):
        if self._junction is None:
            return
        from .timeline_menu import junction
        left_id,right_id=self._junction
        clips=self.doc.data["clips"]
        for left,right in zip(clips,clips[1:]):
            if left["id"]==left_id and right["id"]==right_id:
                plan=junction(self.doc,left,right)
                if plan:
                    try:
                        plan[1]()
                    except ValueError as error:
                        self.editError.emit(str(error))
                return

    def row_at(self, pos):
        return next((k for k, r in self.track_rects if r.contains(pos)), None)

    def _overview_seek(self,x):
        t = clamp((x-self.left)/self.span,0.,1.) * self.duration
        self.scroll = clamp(t-self.visible/2,0.,self.duration-self.visible)
        self.seek.emit(t)

    def _start_scrub(self):
        if not self._scrubbing:
            self._scrubbing = True
            self.scrubStarted.emit()

    def _end_scrub(self):
        if self._scrubbing:
            self._scrubbing = False
            self.scrubEnded.emit()

    def mousePressEvent(self, ev):
        timeline_selection.finish_overlay(self)
        self.magnet.reset()
        self.snap_line = None
        self._click_id = None
        pos = ev.position()
        x, y = pos.x(), pos.y()
        t = self.at(x)
        alt = bool(ev.modifiers() & Qt.KeyboardModifier.AltModifier)
        ctrl = bool(ev.modifiers() & Qt.KeyboardModifier.ControlModifier)
        shift = bool(ev.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        self.setFocus()
        self.skim.emit(-1.0)
        self.hover_x = None
        self._junction=None
        if self.sync_lane.press(ev):
            return
        r,e=self.hit(pos)
        outside=False
        if not alt and ev.button()==Qt.MouseButton.LeftButton and self.mode=="select":
            grip,owner=self._outside_grip(pos)
            if owner:
                r,e,outside=grip,owner,True
        if x<self.gutter and ev.button()==Qt.MouseButton.RightButton:
            row=self._label_row(pos)
            if row:
                self._clear_lane_menu(row,ev.globalPosition().toPoint())
            else:
                self.track_menu(ev.globalPosition().toPoint())
            return
        if ev.button() == Qt.MouseButton.RightButton:
            self.context.emit(ev.globalPosition().toPoint(), e, t)
            return
        if y >= self.height() - self.overview_height:
            if not self.left<=x<=self.left+self.span:
                self.doc.choose()
                self.selected.emit()
                return
            overview = self.overview()
            part = overview.part(x)
            if alt or (part not in ("leading","trailing") and overview.fraction>=.9999):
                self.drag = ("overviewSeek",)
                self._start_scrub()
                self._overview_seek(x)
            elif part in ("leading","trailing"):
                self.drag = ("overviewEdge",part,x,overview)
            else:
                if part=="outside":
                    self.scroll = clamp((x-self.left)/self.span*self.duration-self.visible/2,
                                        0.,self.duration-self.visible)
                    overview = self.overview()
                self.drag = ("overview",x,overview)
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
            self.update()
            return
        head=self.x(self.doc.position)
        if self.gutter<=head<=self.width() and abs(x-head)<=11 and 20<=y<=45:
            self.drag = ("head",head-x,pos)
            self.update()
            return
        row=self._row_at(pos)
        if x<self.gutter:
            action,row=label_control(self,pos)
            if ev.button()==Qt.MouseButton.LeftButton:
                self._lane_pressed=self._lane_control(action,row)
                self._lane_hover(self._lane_pressed)
            if action=="tracks":
                self.track_menu(ev.globalPosition().toPoint())
            elif action=="names":
                self.show_tracks=not self.show_tracks
                self.save_track_preferences()
            elif action=="fold":
                self._toggle_folded(row.group)
                return
            elif action=="lock":
                self._toggle_row_lock(row)
            elif action=="eye":
                key=row.key
                if key=="screen":
                    self.displayMode.emit(not self.show_wave)
                elif key in AUDIO_LANES:
                    self.audio_menu(key,ev.globalPosition().toPoint(),row.entries)
                elif key in VISUAL:
                    self._layer_menu(row,ev.globalPosition().toPoint())
                else:
                    self.set_group_hidden(key,True)
            else:
                self.doc.choose()
                self.selected.emit()
            self.update()
            return
        if row and row.more:
            self._all_layers=True
            self._rows_changed(animate=True)
            return
        if row and row.collapsed:
            # EditorTimelineToolsAndGroups.foldedTimeline uses a marquee
            # gesture whose click completion expands the group.
            self.drag=("folded",pos,self.doc.selection[:] if ctrl or shift else [],row.group)
            return
        if e and track(e)=="marker":
            self.doc.choose(e)
            self.selected.emit()
            self.drag=("marker",e["id"],pos,alt)
        elif y<self.ruler_height:
            extended=ctrl or shift
            self.drag=("ruler",pos,extended,self.doc.selection[:] if extended else [])
        elif self.mode == "hand" or ev.button()==Qt.MouseButton.MiddleButton:
            self.drag=("pan",pos,self.scroll,self.scroll_y)
        elif e:
            if self.doc.locked(e):
                if self.mode == "select" and not alt:
                    if ctrl or shift:
                        timeline_selection.extend(self,e,additive=ctrl,shift=shift)
                    else:
                        self._range_anchor = e["id"]
                        self.doc.choose(e)
                        at = timeline_selection.reveal(self.doc,e)
                        if at is not None:
                            self.seek.emit(at)
                    self.selected.emit()
                    self.update()
                return
            if (self.mode == "cut" or alt) and e["duration"] > 0:
                # EditorTimelineToolsAndGroups.cutTimeline: retain a magnetic target exactly,
                # otherwise use the same nominal frame grid as the ruler.
                cut=self._ruler_time(x,ev)
                self.magnet.reset()
                self.snap_line=None
                if track(e)=="screen":
                    margin=1./frame_rate(self.doc.data,self.doc.position)
                    if cut-e["start"]<=margin or finish(e)-cut<=margin:return
                before=self.doc.revision
                self.doc.split(cut,e)
                if self.doc.revision!=before:
                    self.seek.emit(cut)
                    self.selected.emit()
                self.update()
                return
            edge=self._edge(e,r,x)
            if track(e)=="key":
                from .keyboard_track import select
                if self.sync_lane.active():return
                was_selected=self.doc.selection==[e["id"]]
                select(self,e,seek=not was_selected)
                if edge:
                    self.drag=("item",e["id"],pos,edge,e["start"],finish(e),self.pps)
                elif was_selected:self.seek.emit(self._frame_time(t))
                return
            if edge and track(e)=="screen" and not outside:
                e,edge=self._seam(e,x,edge,not shift and not ctrl)
            retime=ctrl and not shift and track(e)=="screen" and edge=="right" and e.get("speed")
            if retime:
                self.doc.choose(e)
            elif ctrl or shift:
                timeline_selection.extend(self,e,additive=ctrl,shift=shift)
            else:
                self._range_anchor = self._click_id = e["id"]
                # Keep an existing group draggable until mouse-up resolves
                # whether this was a direct pick or a move.
                if e["id"] not in self.doc.selection:
                    self.doc.choose(e)
            if e["id"] in self.doc.selection and (retime or not ctrl and not shift):
                self.drag=("item",e["id"],pos,"rate" if retime else edge,e["start"],timeline_movement.end(e),self.pps)
            self.selected.emit()
        elif row and row.key=="key":
            self.doc.choose()
            self.selected.emit()
        elif row and row.key in VISUAL and self.mode=="select":
            # The picture/title content shape covers clips and handles. In
            # v0.4.3 an empty press falls through to the workspace tap, not
            # the audio-lane marquee. See editor-select-range on macOS.
            self.drag=("visual-gap",pos)
        elif (row and row.key in timeline_ranges.CREATABLE and self.mode=="select"
              and not (ctrl or shift or alt) and row.lock(self.doc) not in self.doc.data["locks"]):
            self.drag=("create",)
            self.creation=timeline_ranges.RangeDrag.begin(self,row.key,ev)
        else:
            extended=ctrl or shift
            self.drag=("empty",pos,self.doc.selection[:] if extended else [],extended)
        self.update()

    def snap(self,t,ev,omit=None,*,keep_alt=False,keep_ctrl=False,offsets=(0.,),initial=(),limits=None):
        if not self.snapping:
            self.snap_line=None
            self.magnet.reset()
            return t
        bypass=Qt.KeyboardModifier.ShiftModifier
        if not keep_ctrl:
            bypass |= Qt.KeyboardModifier.ControlModifier
        if not keep_alt:
            bypass |= Qt.KeyboardModifier.AltModifier
        def candidates():
            yield 0.
            yield self.doc.duration
            if not self.drag or self.drag[0] not in ("head","scrub","ruler"):
                yield self.doc.position
            excluded = {omit}
            if self.drag and self.drag[0]=="item" and not self.drag[3]:
                excluded.update(self.doc.selection)
            for e in self.doc.items(auxiliary=True):
                if e["id"] not in excluded and track(e) not in self.doc.data["hidden"]:
                    yield e["start"]
                    yield timeline_movement.end(e)
        legal=(lambda:(stamp for stamp in candidates() if limits[0]<=stamp<=limits[1])) if limits else candidates
        value = self.magnet.resolve(t, offsets, initial, self.pps, bool(ev.modifiers() & bypass), legal)
        if self.magnet.target is not None and self.magnet.target != self.snap_line:
            self._pulse.play(start=0.)
        self.snap_line=self.magnet.target
        return value

    def _marquee(self,origin,pos,initial):
        timeline_selection.sweep(self,origin,pos,initial)

    def _ruler_gesture(self,pos,ev,ended):
        _,origin,extended,selection=self.drag
        dx=abs(pos.x()-origin.x())
        dy=pos.y()-origin.y()
        if math.hypot(dx,dy)<=3:
            if not ended:
                return
            if not extended and not any(track(e)=="key" for e in self.doc.selected()):
                self.doc.choose()
                self.selected.emit()
            self._start_scrub()
            self.seek.emit(self._ruler_time(pos.x(),ev))
        elif origin.y()<18 or extended or (dy>=6 and (pos.y()>=self.ruler_height or dy>=dx*.5)):
            self.drag=("box",origin,selection)
            self._marquee(origin,pos,selection)
        elif dx>=12 or ended:
            self.drag=("scrub",0.)
            self._start_scrub()
            self.seek.emit(self._ruler_time(pos.x(),ev))

    def mouseMoveEvent(self, ev):
        if self.sync_lane.move(ev):
            return
        pos = ev.position()
        x, y = pos.x(), pos.y()
        t = self.at(x)
        if not self.drag:
            self._header_hover(pos)
            action,label_row=label_control(self,pos)
            self._lane_hover(self._lane_control(action,label_row))
            self.hover_overview = (y >= self.height()-self.overview_height
                                   and self.left<=x<=self.left+self.span)
            row=self._row_at(pos)
            self.hover_lane = ("more" if row and row.more and self.left<=x<=self.left+self.span
                               else self._lane_identity(label_row) if label_row else None)
            self.hover_track = row.key if row and x>=self.gutter else None
            self.hover_x = x if y < self.height() - self.overview_height and x >= self.gutter else None
            if self.hover_overview:
                self._clip_hover(None)
                overview = self.overview()
                part = overview.part(x)
                self.setCursor(Qt.CursorShape.SizeHorCursor if part in ("leading","trailing") else
                               Qt.CursorShape.PointingHandCursor if overview.fraction>=.9999 else
                               Qt.CursorShape.OpenHandCursor)
                if self.hover_enabled:
                    self.skim.emit(-1.)
                self.update()
                return
            r,e=self.hit(pos)
            grip,owner=self._outside_grip(pos)
            if owner and self.mode=="select":
                r,e=grip,owner
            self._clip_hover(e.get("id") if e else None)
            self._marker_alt = bool(ev.modifiers() & Qt.KeyboardModifier.AltModifier)
            marker = e and track(e)=="marker"
            edge = self.mode=="select" and self._edge(e,r,x)
            if marker:
                a,b=self.x(e["start"]),self.x(finish(e))
                inner=min(6.,(b-a)/3)
                edge=self._marker_alt or (b>a and (a-6<=x<=a+inner or b-inner<=x<=b+6))
            self.setCursor(Qt.CursorShape.SizeHorCursor if edge else Qt.CursorShape.OpenHandCursor
                           if marker or self.mode=="hand" else self._cut_cursor()
                           if self.mode=="cut" and y>=self.ruler_height and x>=self.gutter
                           else Qt.CursorShape.ArrowCursor)
            if self.hover_enabled:
                self.skim.emit(t if self.hover_x is not None else -1.0)
            self.update()
            return
        action, *args = self.drag
        if action=="marker":
            self._marker_gesture(pos,ev,False)
        elif action=="create" and self.creation:
            self.creation.move(self,ev)
        elif action=="ruler":
            self._ruler_gesture(pos,ev,False)
        elif action in ("empty","folded"):
            if math.hypot(x-args[0].x(),y-args[0].y())>3:
                self.drag=("box",*args[:2])
                self._marquee(args[0],pos,args[1])
        elif action == "pan":
            origin, scroll, y0 = args
            self.scroll = clamp(scroll - (x - origin.x()) / self.pps, 0, self.duration - self.visible)
            self.scroll_y = clamp(y0 - (y - origin.y()), 0, self.max_y)
        elif action in ("head","scrub"):
            if self._scrubbing or action=="scrub" or math.hypot(x-args[1].x(),y-args[1].y())>3:
                self._start_scrub()
                self.seek.emit(self._ruler_time(x+args[0],ev))
        elif action == "overview":
            self.scroll = args[1].pan(x-args[0])*self.duration
        elif action == "overviewSeek":
            self._overview_seek(x)
        elif action == "overviewEdge":
            part,x0,overview = args
            a,b = overview.resized(part,x-x0)
            self.set_zoom(1./(b-a))
            self.scroll = clamp(a*self.duration,0.,self.duration-self.visible)
        elif action == "box":
            self._marquee(args[0],pos,args[1])
        elif action == "item":
            item_id,origin,edge,begin,end,initial_scale=args
            threshold=1 if (self.doc.lookup(item_id) or {}).get("type")=="key" else 3
            if (math.hypot(pos.x()-origin.x(),pos.y()-origin.y())<threshold
                    and self.doc._gesture is None and self.primary_draft is None and self.drop_target is None):
                return
            self._click_id = None
            self._junction=None
            delta = (x-origin.x())/initial_scale
            if (item:=self.doc.lookup(item_id)) and track(item)=="screen":
                if edge:
                    draft=timeline_drop.PrimaryDraft.propose(self,item,edge,begin,end,delta,ev)
                    if draft!=self.primary_draft:
                        self.primary_draft=draft
                        self._start_scrub()
                        self.skim.emit(draft.preview)
                else:
                    self.drop_target=timeline_drop.destination(self,item,origin,pos,delta,ev)
                    self.primary_draft=(None if self.drop_target else timeline_drop.Reorder.propose(self,item,delta,ev))
                    self.drag_line=self.primary_draft.insertion if self.primary_draft else None
                self.update()
                return
            self.doc.begin("拖动片段")
            self.doc.rewind_gesture()
            item = self.doc.lookup(item_id)
            if not item:
                return
            self.drop_target=(timeline_drop.destination(self,item,origin,pos,delta,ev) if not edge else None)
            if self.drop_target and self.drop_target.kind in ("toOverlay","toMain"):
                self.drag_line=None
            elif track(item)=="key" and edge:
                from .keyboard_track import trim_edge
                trim_edge(self,item,edge=="left",delta,ev)
            elif item.get("type") in timeline_movement.TYPES:
                offsets=(0.,) if edge=="left" else (end-begin,) if edge=="right" else (0.,end-begin)
                target=self.snap(begin+delta,ev,item_id,offsets=offsets,initial=(begin,end))
                timeline_movement.edit(self.doc,item,edge,target-begin)
                edges=(item["start"],timeline_movement.end(item))
                self.magnet.validate(edges[:1] if edge=="left" else edges[1:] if edge=="right" else edges)
                self.snap_line=self.magnet.target
            else:
                offsets=(0.,) if edge=="left" else (end-begin,) if edge=="right" else (0.,end-begin)
                target=self.snap(begin+delta,ev,item_id,offsets=offsets,initial=(begin,end))
                timeline_selection.drag_overlay(self,item,edge,target-begin)
                edges=(item["start"],finish(item))
                self.magnet.validate(edges[:1] if edge=="left" else edges[1:] if edge=="right" else edges)
                self.snap_line=self.magnet.target
        self.update()

    def mouseReleaseEvent(self, ev):
        if self._lane_pressed is not None:
            self._lane_pressed=None
            self.update()
        if self.sync_lane.release(ev):
            return
        if self.drag:
            pos=ev.position()
            mode,*args=self.drag
            if mode=="marker":
                self._marker_gesture(pos,ev,True)
            elif mode=="create" and self.creation:
                creation,self.creation=self.creation,None
                creation.commit(self,ev)
            elif mode=="ruler":
                self._ruler_gesture(pos,ev,True)
            elif mode=="visual-gap":
                if math.hypot(pos.x()-args[0].x(),pos.y()-args[0].y())<=3:
                    self.doc.choose()
                    self.selected.emit()
            elif mode in ("empty","folded"):
                if math.hypot(pos.x()-args[0].x(),pos.y()-args[0].y())>3:
                    self._marquee(args[0],pos,args[1])
                elif mode=="folded":
                    self.drag=None
                    self._toggle_folded(args[2])
                    return
                elif not args[2]:
                    self.doc.choose()
                    self.seek.emit(self._ruler_time(pos.x(),ev))
                self.selected.emit()
            elif mode in ("head","scrub"):
                if self._scrubbing or mode=="scrub" or math.hypot(pos.x()-args[1].x(),pos.y()-args[1].y())>3:
                    self._start_scrub()
                    self.seek.emit(self._ruler_time(pos.x()+args[0],ev))
            elif mode=="box":
                self._marquee(args[0],pos,args[1])
            elif mode in ("overview","overviewEdge","overviewSeek","pan"):
                self.mouseMoveEvent(ev)
                if mode.startswith("overview"):
                    self.unsetCursor()
            elif mode=="item" and (self.primary_draft or self.drop_target or math.hypot(pos.x()-args[1].x(),pos.y()-args[1].y())>=3):
                self.mouseMoveEvent(ev)
        if self.drag and self.drag[0] == "item":
            item = self.doc.lookup(self.drag[1])
            if self.primary_draft and item:
                draft=self.primary_draft
                self.primary_draft=None
                try:
                    draft.commit(self,item)
                except (ValueError,OSError,RuntimeError) as error:
                    self.skim.emit(-1.)
                    self.editError.emit(str(error))
            elif self.drop_target and item:
                try:
                    timeline_drop.commit(self,self.drop_target,item)
                except (ValueError,OSError,RuntimeError) as error:
                    self.doc.commit(cancel=True)
                    self.editError.emit(str(error))
            elif self._junction and self.doc._gesture is None:
                self._resolve_junction()
            elif item and self._click_id == item["id"] and self.doc._gesture is None:
                self.doc.choose(item)
                at = timeline_selection.reveal(self.doc,item)
                if at is not None:
                    self.seek.emit(at)
            self.doc.commit()
        self._click_id = None
        timeline_selection.finish_sweep(self)
        timeline_selection.finish_overlay(self)
        if self.drag and self.drag[0] in ("box", "item"):
            self.selected.emit()
        self.magnet.reset()
        self.drop_target=None
        self.primary_draft=None
        self.drag = self.select_box = self.drag_line = self.snap_line = self._junction = self._marker_draft = None
        self._end_scrub()
        self.update()

    def cancel_drag(self):
        self._click_id = None
        timeline_selection.finish_overlay(self)
        timeline_selection.finish_sweep(self,cancel=True)
        self.magnet.reset()
        self.drop_target=None
        if self.primary_draft:
            self.skim.emit(-1.)
        self.primary_draft=None
        self.creation=None
        self.sync_lane.cancel()
        self.doc.commit(cancel=True)
        self._marker_draft = None
        self.drag = self.select_box = self.drag_line = self.snap_line = self._junction = self._marker_draft = None
        self._end_scrub()
        self.update()

    def mouseDoubleClickEvent(self, ev):
        self._end_scrub()
        if self.sync_lane.double_click(ev):
            return
        if ev.position().y()<self.ruler_height and ev.position().x()>=self.gutter:
            if "marker" not in self.doc.data["locks"] and not ev.modifiers():
                _,e=self.hit(ev.position())
                if e and track(e)=="marker":
                    self.doc.choose(e)
                    self.selected.emit()
                    self.rename_marker(e)
                else:
                    t=self._ruler_time(ev.position().x(),ev)
                    self.snap_line=None
                    from .marker_menu import current, remove
                    marker=current(self.doc,t)
                    if marker:
                        remove(self.doc,marker)
                    else:
                        self.addMarker.emit(t,0.)
        elif ev.position().y() >= self.height() - self.overview_height:
            if self.left<=ev.position().x()<=self.left+self.span:
                self.drag=None
                self.unsetCursor()
                self.set_zoom(1.)
        else:
            _, e = self.hit(ev.position())
            if e and e.get("type")=="key":
                if not ev.modifiers() and not self.sync_lane.active() and self.mode=="select":
                    from .keyboard_track import manage
                    manage(self,e)
            elif e:
                self.seek.emit(e["start"])
                self.doubleClicked.emit(e)
        self.drag = None

    def event(self,event):
        from PySide6.QtCore import QEvent
        if event.type()==QEvent.Type.Hide and hasattr(self,"incoming") and self.incoming.item:
            self._clear_drop(restore_layout=False)
        if event.type()==QEvent.Type.ToolTip:
            from html import escape
            from PySide6.QtWidgets import QToolTip
            hint="" if self.drag else help_at(self,event.pos())
            if hint:
                # Display recording names as plain text even when they contain
                # HTML metacharacters.
                QToolTip.showText(event.globalPos(),"<span>"+escape(hint)+"</span>",self)
            else:
                QToolTip.hideText()
                event.ignore()
            return True
        if (event.type() in (QEvent.Type.UngrabMouse,QEvent.Type.WindowDeactivate,QEvent.Type.Hide)
                and getattr(self,"drag",None)
                and (self._scrubbing or self.drag[0] in ("ruler","head") or self.drag[0].startswith("overview"))):
            self.cancel_drag()
            self.unsetCursor()
        if event.type()==QEvent.Type.NativeGesture and event.gestureType()==Qt.NativeGestureType.ZoomNativeGesture:
            delta=event.value()
            if math.isfinite(delta) and abs(delta)>.001:
                anchor=self.at(event.position().x())
                self.set_zoom(self.zoom*1.24**clamp(delta*5,-48.,48.),anchor)
            event.accept()
            return True
        return super().event(event)

    def wheelEvent(self,ev):
        # EditorTimelineScrollWheelPolicy: use the dominant axis, since a
        # precision touchpad sends small deltas on both axes during a pan.
        pixels=ev.pixelDelta()
        precise=not pixels.isNull()
        diff=pixels if precise else ev.angleDelta()
        if diff.isNull():
            ev.accept()
            return
        horizontal=abs(diff.x())>abs(diff.y())
        shift=bool(ev.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        control=bool(ev.modifiers() & Qt.KeyboardModifier.ControlModifier)
        x=ev.position().x()
        if horizontal or shift:
            delta=diff.x() if horizontal else diff.y()
            seconds=delta/self.pps if precise else delta/120*self.visible*.12
            self.scroll=clamp(self.scroll-seconds,0.,self.duration-self.visible)
        elif x<self.gutter or self.max_y>0 and not control:
            distance=diff.y() if precise else diff.y()*.3
            self.scroll_y=clamp(self.scroll_y-distance,0.,self.max_y)
        else:
            delta=diff.y()/(36 if precise else 120)
            if abs(delta)>.01:
                self.set_zoom(self.zoom*1.24**clamp(delta,-48.,48.),self.at(x))
        if self.hover_x is not None and self.hover_enabled:
            self.skim.emit(self.at(x))
        self.update()
        ev.accept()

    def leaveEvent(self, ev):
        self._lane_hover(None)
        self._lane_pressed=None
        self.hover_track = None
        self.hover_x = self.hover_lane = None
        self._clip_hover(None)
        self._header_hover(None)
        self.hover_overview = False
        if not self._scrubbing:
            self.skim.emit(-1.0)
        self.update()

    def dragEnterEvent(self, ev):
        from .title_library import TitleTile,TITLE_MIME
        if (movement_mode(ev.mimeData()) or any(u.isLocalFile() for u in ev.mimeData().urls())
                or (ev.mimeData().hasFormat(TITLE_MIME) and isinstance(ev.source(),TitleTile))):
            # EditorMediaDrag.dropEntered both inspects the payload and sets
            # its location. A temporary layer can shift this widget upward.
            host=self.window()
            point=self.mapTo(host,ev.position())
            self.incoming.begin(next(self._drop_items(ev),None),ev.source())
            self._preview_drop(ev,self.mapFrom(host,point))
            ev.acceptProposedAction()

    def _drop_items(self,ev):
        """Read the current local payload before resolving any temporary lane."""
        from . import media
        from .asset_bin import MediaList
        from .sound_library import SoundTile
        from .title_library import TitleTile,TITLE_MIME
        mode=movement_mode(ev.mimeData())
        if mode:
            yield ("movement",mode,None)
            return
        src=ev.source()
        if ev.mimeData().hasFormat(TITLE_MIME) and isinstance(src,TitleTile):
            yield ("title",src,None)
            return
        def recording(path):
            return (any(e.get("path")==path for e in self.doc.data.get("recordings",()))
                    or any(e.get("path")==path and not e.get("inserted_id") for e in self.doc.data["clips"]))
        for url in ev.mimeData().urls():
            if not url.isLocalFile():
                continue
            path=Path(url.toLocalFile())
            kind=media.kind(path)
            if path.suffix.lower() in (".srt",".vtt"):
                kind="subtitle"
            elif kind=="video" and recording(str(path)):
                kind="recording"
            span=src.span(str(path)) if isinstance(src,(MediaList,SoundTile)) else None
            yield (kind,str(path),span)

    def _media_drop(self, ev,point=None):
        """Resolve each local source independently, retaining the bin's I/O marks."""
        pos=ev.position() if point is None else point
        t=timeline_drop.media_time(self,ev)
        for kind,item,span in self._drop_items(ev):
            target="screen" if kind=="movement" else timeline_drop.media_target(self,pos,kind)
            if target is None:
                continue
            if kind=="title":
                from .timeline_incoming import title_time
                at=title_time(self.doc,item,target,t)
                if at is None:
                    continue
            else:
                at=timeline_drop.insertion_time(self.doc,t) if target=="screen" and kind!="movement" else t
            yield (kind,item,at,target,span)

    def _clear_drop(self,*,committed=False,restore_layout=True):
        self.drag_line=self.snap_line=None
        self.magnet.reset()
        self.incoming.end(committed,restore_layout)
        self.update()

    def _preview_drop(self,ev,point=None):
        first=next(self._media_drop(ev,point),None)
        if not first:
            # Remain a candidate while over the ruler or a non-target row.
            self.drag_line=self.snap_line=None
            self.magnet.reset()
            self.incoming.clear_location()
            return False
        self.drag_line=first[2]
        if first[0]=="audio":
            span=first[4]
            length=span[1]-span[0] if span else .25
            self.drag_line=clamp(self.drag_line,0.,max(0.,self.duration-min(.25,length)))
        self.incoming.locate(first)
        self.update()
        return True

    def dragMoveEvent(self, ev):
        if self._preview_drop(ev):
            ev.acceptProposedAction()
        else:
            ev.ignore()

    def dragLeaveEvent(self, ev):
        self._clear_drop()

    def dropEvent(self, ev):
        entries=list(self._media_drop(ev))
        self._clear_drop(committed=bool(entries))
        if not entries:
            ev.ignore()
            return
        # Repeated insertion at the same output time reverses primary clips.
        if entries[0][3]=="screen":
            entries.reverse()
        for kind,source,t,target,span in entries:
            if kind=="movement":
                self.dropMovement.emit(source,t)
            elif kind=="title":
                spec=source.spec()
                if "title_scene_id" in spec:
                    spec["on_main"]=target=="screen" and source.main
                elif "title_template" in spec:
                    spec["on_main"]=None if target=="screen" else False
                layer=timeline_drop.lane_number(target,"layer")
                if layer is not None:
                    spec=spec|dict(layer=layer)
                self.dropTitle.emit(spec,t)
            elif span is not None:
                self.dropSpan.emit(source,t,target,span)
            else:
                self.dropPath.emit(source,t,target)
        ev.acceptProposedAction()
