"""Lane projection matching EditorTimelineOverlayTracks and TimelineTrackLocks.

Rows are editor state only. Hiding a lane or folding related rows must not
change an effect's enabled flag, its sound, or its compositing order.
"""
from __future__ import annotations

from dataclasses import dataclass
from collections import Counter, defaultdict

from .document import clamp, finish, track, lock_key
from .theme import tr

AUDIO=("music","voiceover","sound")
VISUAL=("text","sticker","motion")
EFFECTS=("screen_effects","blur")
MOTION=("zoom","tilt","camera")
GROUPS={"text":("text",),"sticker":("sticker","motion"),"motion":("sticker","motion"),
        **dict.fromkeys(AUDIO,AUDIO),**dict.fromkeys(EFFECTS,EFFECTS)}
FOLD_TITLES={"layers":("画面层","timeline.stack"),"audio":("音频","timeline.music"),
             "effects":("画面效果","timeline.focus"),"lens":("运镜与效果","timeline.motion")}


class TrackPreferences:
    """EditorTimelineView @AppStorage values, independent of the project file."""
    _labels="editor.timeline.labelsCollapsed"
    _folded="editor.timeline.collapsedGroups"
    _hidden="editor.timeline.hiddenPostLanes"
    # TimelinePostLane.visibilityKey. Screen effects and motion tracks instead
    # use the transient visibleTracks mask, just like recording locks.
    post={"titles":("text",),"pictures":("sticker","motion"),
          "subtitles":("subtitle",),"audio":AUDIO}

    def __init__(self,timeline,settings):
        self.settings=settings
        def names(key,default=""):
            return set(filter(None,str(settings.value(key,default)).split(",")))
        timeline.show_tracks=not settings.value(self._labels,False,type=bool)
        timeline.folded=names(self._folded,"effects") & FOLD_TITLES.keys()
        hidden=names(self._hidden)
        # EditorTimelineDerivedPresentationCache.hiddenPostLanes accepts
        # older builds' shared title/picture key.
        if "layers" in hidden:
            hidden.update(("titles","pictures"))
        for name,keys in self.post.items():
            if name in hidden:
                timeline.doc.track_visibility(keys,hidden=True)
        self.previous=self._state(timeline)

    def _state(self,timeline):
        hidden=set(timeline.doc.data.get("hidden",()))
        return {
            self._labels:not timeline.show_tracks,
            self._folded:",".join(sorted(timeline.folded)),
            self._hidden:",".join(sorted(k for k,keys in self.post.items() if hidden.intersection(keys))),
        }

    def update(self,timeline):
        if timeline.doc._gesture is not None:
            return
        state=self._state(timeline)
        for key,val in state.items():
            if val!=self.previous[key]:
                self.settings.setValue(key,val)
        self.previous=state


@dataclass
class Row:
    key: str
    size: float
    items: list
    packed: int=0
    count: int=1
    all_items: list|None=None
    group: str|None=None
    collapsed: bool=False
    layer: int|None=None
    more: int=0
    recording: bool=False
    label_y: float|None=None
    audio_lane: int|None=None

    def values(self):
        return self.key,self.size,self.items,self.packed,self.count

    @property
    def entries(self):
        return self.all_items if self.all_items is not None else self.items

    def lock(self,doc):
        if self.entries:
            example=self.entries[0]
            if track(example) in doc.data["locks"]:
                return track(example)
            return lock_key(example)
        return self.key

    def label(self,default):
        if self.collapsed:
            return FOLD_TITLES[self.group]
        if self.key in AUDIO:
            keys={track(e) for e in self.entries}
            if self.recording or keys=={"voiceover"}:
                return "旁白","timeline.music"
            if keys=={"sound"}:
                return "音效","timeline.wave"
            return ("音乐" if keys=={"music"} else "音频"),"timeline.music"
        if self.key in ("sticker","motion"):
            kinds={e["type"] for e in self.entries}
            sym="picture" if kinds=={"image"} else "spark" if kinds=={"motion"} else "layers"
            return "叠加","timeline."+sym
        if self.key=="blur":
            return "柔化与突出","timeline.focus"
        return default


def lane_rows(doc,available,folded,all_layers,live,compression,preview=None):
    """Order by actual compositing layer, not by effect type or creation order."""
    dragging_visual=bool(preview and preview.visual)
    dragging_sound=bool(preview and preview.audio)
    keys=[k for k in available if k=="screen" or k not in doc.data["hidden"]
          or (dragging_visual and k in VISUAL) or (dragging_sound and k in AUDIO)]
    groups={k:[] for k in keys}
    for e in doc.items(auxiliary=True):
        k=track(e)
        if k in groups:
            groups[k].append(e)
    t=compression
    pitch={"text":41,"subtitle":42,"music":52,"voiceover":52,"sound":41,"sticker":50,"motion":41,
           "key":34-4*t,"zoom":38-3*t,"tilt":38-3*t,"camera":38-3*t,"screen":88-25*t}
    result=[]
    def append(k,items,group=None,layer=None,recording=False,audio_lane=None):
        # TimelineRowMetrics.packLaneRows allows 5 ms of boundary drift.
        rows=[]
        ends=[]
        if not items or k in ("screen","key",*MOTION):
            rows=[items]
        else:
            for item in sorted(items,key=lambda x:x["start"]):
                index=next((i for i,end in enumerate(ends) if end<=item["start"]+.005),None)
                if index is None:
                    ends.append(finish(item))
                    rows.append([item])
                else:
                    ends[index]=finish(item)
                    rows[index].append(item)
        if recording and items:
            rows.append([])
        size=pitch.get(k,38)
        if k=="sound" and any(track(e)!="sound" for e in items):
            size=52
        for index,row in enumerate(rows):
            result.append(Row(k,size,row,index,len(rows),items,
                              group if not index else None,False,layer,recording=recording and not row,
                              audio_lane=audio_lane))
    def collected(keys):
        return [e for k in keys for e in groups.get(k,())]
    if "key" in groups:
        append("key",groups["key"])
    visual=collected(VISUAL)
    if dragging_visual and not visual:
        append("sticker",[],"layers",0)
    if visual:
        if "layers" in folded and not dragging_visual:
            result.append(Row("sticker",28,visual,group="layers",collapsed=True))
        else:
            visible=sorted({e.get("layer",0) for e in visual},reverse=True)
            limit=len(visible) if all_layers else min(len(visible),3)
            first="layers"
            for layer in visible[:limit]:
                at=[e for e in visual if e.get("layer",0)==layer]
                titles=[e for e in at if track(e)=="text"]
                pictures=[e for e in at if track(e)!="text"]
                if titles:
                    append("text",titles,first,layer)
                    first=None
                if pictures:
                    key="motion" if all(track(e)=="motion" for e in pictures) else "sticker"
                    append(key,pictures,first,layer)
                    first=None
            if limit<len(visible):
                result.append(Row("sticker",28,[],more=len(visible)-limit))
    for k in ("subtitle","screen"):
        if k in groups:
            append(k,groups[k])
    motion=[k for k in MOTION if k in groups]
    effects=collected(EFFECTS)
    lens="lens" if motion and (len(motion)>1 or effects) else None
    if lens and lens in folded:
        result.append(Row("zoom",pitch["zoom"],collected(motion)+effects,group=lens,collapsed=True))
    else:
        for k in motion:
            append(k,groups[k],lens)
            lens=None
        if effects:
            if "effects" in folded:
                result.append(Row("screen_effects",28,effects,group="effects",collapsed=True))
            else:
                first="effects"
                for k in EFFECTS:
                    if k in groups:
                        append(k,groups[k],first)
                        first=None
    if "cursor" in groups:
        append("cursor",groups["cursor"])
    audio=collected(AUDIO)
    active=getattr(live,"active",False)
    if audio and "audio" in folded and not active and not dragging_sound:
        result.append(Row("music",28,audio,group="audio",collapsed=True))
    else:
        banks=defaultdict(list)
        for e in audio:
            # Earlier Windows projects have no explicit lane. Keep their
            # music, narration and sound effects independently selectable.
            ident=(0,e["lane"]) if "lane" in e else (1,AUDIO.index(track(e)))
            banks[ident].append(e)
        active_key=(0,getattr(live,"lane",0)) if active else None
        if active:
            banks.setdefault(active_key,[])
        if dragging_sound:
            # EditorTimelineOverlayTracks.audioLanes reserves a genuinely free
            # lane for the drag without changing any saved settings or content.
            next_lane=max((e.get("lane",0) for e in audio),default=-1)+1
            if active_key:next_lane=max(next_lane,active_key[1]+1)
            while f"audio:{next_lane}" in doc.data["locks"]:
                next_lane+=1
            banks[(2,next_lane)]=[]
        first="audio"
        for ident,entries in sorted(banks.items()):
            key="voiceover" if ident==active_key else track(entries[0]) if entries else "music"
            lane=entries[0].get("lane",0) if entries else ident[1]
            append(key,entries,first,recording=ident==active_key,audio_lane=lane)
            first=None
    return result


def fit_rows(rows,free,natural=False):
    fixed=sum(row.size for row in rows if row.key=="key")
    base=sum(row.size for row in rows if row.key!="key" and not row.packed)
    scale=1. if natural else clamp((free-10-fixed)/max(1.,base),.86,1.)
    for row in rows:
        row.size=(row.size if row.key=="key" else row.size*scale)+(10 if row.key=="screen" else 0)
    return rows


def menu_rows(timeline):
    available=timeline.available()
    hidden=timeline.doc.data["hidden"]
    count=Counter(track(e) for e in timeline.doc.items(auxiliary=True))
    top=[("显示轨道",None)]
    for key,title,sym in (("key","按键","keyboard"),("zoom","运镜","zoom"),("tilt","屏幕 3D","cube"),
                          ("camera","镜头","video"),("screen_effects","画面效果","focus"),
                          ("text","标题","title"),("sticker","叠加","stack"),
                          ("subtitle","字幕","caption"),("music","音频","music")):
        if key=="key" and key not in available:
            continue
        keys=GROUPS.get(key,(key,))
        present=any(k in available for k in keys)
        enabled=present or key=="tilt" or key=="camera" and any(c.get("camera") for c in timeline.doc.data["clips"])
        visible=present and (timeline.keys_expanded if key=="key" else any(k in available and k not in hidden for k in keys))
        count_here=sum(count[k] for k in keys)
        display=tr(title)+(f"\t{count_here}" if count_here else "")
        action=lambda k=key,state=visible:timeline.set_group_hidden(k,state)
        top.append((display,action if enabled else None,"timeline."+sym,visible))
    return top

