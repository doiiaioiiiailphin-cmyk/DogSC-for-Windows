"""Pointer targets for EditorTimelineLaneLabel and EditorTimelineTrackVisibility."""
from __future__ import annotations

from .document import track
from .theme import ink,tr
from .timeline_tracks import AUDIO,VISUAL


def label_control(timeline,pos):
    """Return only the actual button, not the surrounding label or row."""
    x,y=pos.x(),pos.y()
    gutter=timeline.gutter
    if x<0 or x>=gutter:
        return None,None
    if y<timeline.ruler_height:
        if abs(y-(timeline.ruler_height+18)/2)>=11:
            return None,None
        if timeline.show_tracks:
            if 8.5<=x<8.5+(61 if ink.language=="en" else 48):
                return "tracks",None
            if gutter-28<=x<gutter-6:
                return "names",None
        elif abs(x-(gutter+2.5)/2)<11:
            return "names",None
        return None,None
    row=timeline._label_row(pos)
    if row is None or row.more or row.label_y is None:
        return None,None
    dy=abs(y-row.label_y)
    if dy<12 and row.group and (row.collapsed or x<12 or not timeline.show_tracks):
        return "fold",row
    if dy<11 and timeline.show_tracks and not row.collapsed and row.key!="camera_sync":
        if gutter-25<=x<gutter-5:
            return "eye",row
        if gutter-45<=x<gutter-25 and row.key!="key":
            return "lock",row
    return None,row


def _stamp(t):
    cs=max(0,int(t*100))
    return f"{cs//6000}:{cs//100%60:02d}.{cs%100:02d}"


def _primary(timeline,item):
    # EditorTimelinePrimaryTrack.clipHelp uses the source range for a
    # secondary recording, and output duration for the main/plain video.
    if item["id"] in timeline._source_ordinals:
        name=timeline._source_names[item["source_id"]][0]
        start=item.get("in",0.)
        end=start+item["duration"]*item.get("speed",1.)
        return f"{name} · {_stamp(start)} – {_stamp(end)}"
    for i,clip in enumerate(timeline.doc.data["clips"],1):
        if clip["id"]==item["id"]:
            return (tr("主片段 %lld · %@ · Shift 连选 · Ctrl 增减选择 · Alt 单击切分")
                    .replace("%lld",str(i)).replace("%@",_stamp(item["duration"])))
    return ""


def help_at(timeline,pos):
    if pos.x()<timeline.gutter:
        action,row=label_control(timeline,pos)
        if action=="tracks":
            return tr("显示轨道")
        if action=="names":
            return tr("收起轨道名称" if timeline.show_tracks else "展开轨道名称")
        if row is None:
            return ""
        if action=="fold":
            return tr("展开这一组" if row.collapsed else "折叠这一组")
        from .timeline import TRACK_NAMES
        title=tr(row.label(TRACK_NAMES[row.key])[0])
        if action=="lock":
            locked=row.lock(timeline.doc) in timeline.doc.data["locks"]
            return tr("解锁“%@”" if locked else "锁定“%@”").replace("%@",title)
        if action=="eye":
            if row.key=="screen":
                return tr("显示画面缩略图与波形" if timeline.show_wave else "隐藏画面缩略图，仅显示波形")
            if row.key in AUDIO:
                return tr("音轨声音与显示")
            if row.key in VISUAL:
                layers={e.get("layer",0) for e in timeline.doc.data["effects"] if track(e) in VISUAL}
                if len(layers)>1:
                    return tr("图层顺序与显示")
            return tr("隐藏“%@”轨道；效果仍然生效").replace("%@",title)
        return title
    if pos.y()>=timeline.height()-timeline.overview_height:
        if timeline.left<=pos.x()<=timeline.left+timeline.span:
            return tr("拖动中间平移，拖动两端缩放，双击全览，按住 Alt 拖动定位播放头")
        return ""
    lane=getattr(timeline,"sync_lane",None)
    if lane and lane.inside(pos):
        for rect,_,_,delta in lane.actions:
            if rect.contains(pos):
                if delta is None:
                    return tr("删除同步点")
                ms=round(abs(delta)*1000)
                if ink.language=="en":
                    return ("Delay" if delta<0 else "Advance")+f" video by {ms} ms"
                return ("画面延后" if delta<0 else "画面提前")+f" {ms} 毫秒"
        return tr("双击空白处添加同步点；单击空白取消选中；调整后自动试听并返回")
    _,item=timeline.hit(pos)
    if not item:
        return ""
    key=track(item)
    if key=="screen":
        return _primary(timeline,item)
    if key=="key":
        from .keyboard_track import label
        return label(item)+" · "+tr("拖动两端修剪，双击管理按键")
    if key=="zoom":
        return tr("单击选中；拖动移动；拖两端调整保持时间；右键可删除")
    if key in ("tilt","camera"):
        return tr("单击选中；拖动移动过渡；拖两端调整时长；右键可删除")
    if key in VISUAL+AUDIO+("screen_effects","subtitle","blur"):
        return tr("拖动中部移动；拖动两端调整时长")
    return ""

