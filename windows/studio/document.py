"""Non-destructive, output-time editing for DogSC.

Clips reference immutable media. The edit list carries source time in seconds.
When primary ranges move, linked overlays and marker addresses move in the
same transaction. No GUI or codec calls live in this module.
"""

from __future__ import annotations

import math
import time
import uuid
from collections import deque
from contextlib import contextmanager
from copy import deepcopy

EPS = 1e-7
MIN_CLIP = 1 / 120
MEDIA_EFFECTS = {"audio", "video", "motion"}
AUXILIARY = ("camera_motion", "screen_effects")
TRACKS = {
    "subtitle": "subtitle",
    "text": "text",
    "image": "sticker",
    "video": "sticker",
    "audio": "music",
    "zoom": "zoom",
    "tilt": "tilt",
    "motion": "motion",
    "blur": "blur",
    "spotlight": "blur",
    "key": "key",
    "marker": "marker",
    "screen": "screen",
    "camera_motion": "camera",
    "screen_effects": "screen_effects",
}


def uid():
    return str(uuid.uuid4()).upper()


def clamp(v, lo, hi):
    return max(lo, min(hi, v))


def number(x, default=0.0):
    try:
        f = float(x)
        return f if math.isfinite(f) else default
    except (TypeError, ValueError):
        return default


def timecode(t, hundredths=True):
    total = int(round(max(0.0, t) * 100))
    s, fraction = divmod(total, 100)
    mn, s = divmod(s, 60)
    h, mn = divmod(mn, 60)
    return (f"{h:d}:" if h else "") + f"{mn:02}:{s:02}" + (f".{fraction:02}" if hundredths else "")


def finish(item):
    return item["start"] + item["duration"]


def track(item):
    if item.get("type") == "motion" and item.get("title_scene_id"):
        return "text"
    if item.get("type") == "audio":
        return {"voiceover":"voiceover","effect":"sound"}.get(item.get("audio_kind") or item.get("kind"),"music")
    return TRACKS.get(item.get("type", "screen"), "sticker")


def lock_key(item):
    """TimelineTrackLock distinguishes adjacent compositing and audio lanes."""
    key = track(item)
    if key in ("sticker","motion","text"):
        return ("titles" if key=="text" else "layer")+":"+str(item.get("layer",0))
    if key in ("music","sound","voiceover") and "lane" in item:
        return "audio:"+str(item["lane"])
    return key


def collection(kind):
    if kind in AUXILIARY:
        return kind
    return "markers" if kind=="marker" else "effects"


def new_clip(path, duration, **kwargs):
    result = dict(
        id=uid(),
        path=str(path),
        start=0.0,
        duration=float(duration),
        source_duration=float(duration),
        speed=1.0,
        volume=1.0,
        muted=False,
        crop=[0.0, 0.0, 1.0, 1.0],
        style={},
    )
    result["in"] = 0.0
    result.update(kwargs)
    return result


def new_project(title, clips, width, height, fps=30, **kwargs):
    doc = dict(
        title=title,
        id=uid(),
        width=int(width),
        height=int(height),
        fps=number(fps, 30) or 30,
        clips=clips,
        duration=0.0,
        effects=[],
        markers=[],
        style={},
        locks=[],
        hidden=[],
        assets=[],
    )
    doc.update(kwargs)
    layout(doc)
    return doc


def layout(doc):
    from .timeline_markers import clip_range
    t = 0.0
    ids = set()
    for c in doc["clips"]:
        c["start"] = t
        if number(c["duration"]) <= EPS or not 0 <= number(c["speed"], -1) <= 100:
            raise ValueError("片段时长或速度无效")
        t += c["duration"]
    doc["duration"] = t
    for key in ("effects", "markers", *AUXILIARY):
        if key in AUXILIARY and key not in doc:
            continue
        valid = []
        for e in doc.get(key, []):
            e["start"] = clamp(number(e["start"]), 0.0, t)
            if key == "markers":
                e["type"] = "marker"
                clip_range(e, t)
            else:
                span=number(e.get("duration"))
                e["duration"] = clamp(span, 0.0, t - e["start"])
                # Explicit motion bodies are editable until the final frame.
                # Only their return window may extend beyond the timeline.
                if (e.get("type") in ("zoom","tilt","camera_motion") and span > e["duration"]+1e-9
                        and (leave:=number(e.get("exit_transition")))>0.):
                    e.setdefault("preferred_exit",leave)
                    e["exit_transition"]=max(0.,leave-(span-e["duration"]))
                if e["duration"] < EPS:
                    continue
            if key in AUXILIARY:
                e["type"] = key
            valid.append(e)
        if key == "markers":
            doc[key] = sorted(valid, key=lambda e: (e["start"], number(e.get("number"))))
        else:
            doc[key] = sorted(valid, key=lambda e: e["start"])
    for e in (
        *doc["clips"],
        *doc["effects"],
        *doc["markers"],
        *doc.get("camera_motion", []),
        *doc.get("screen_effects", []),
    ):
        if not e.get("id") or e["id"] in ids:
            e["id"] = uid()
        ids.add(e["id"])
    return ids


def clip_at(doc, t):
    clips = doc["clips"]
    if not clips:
        return None
    return next(
        (c for c in clips if c["start"] - EPS <= t < finish(c) - EPS), clips[0] if t <= 0 else clips[-1]
    )


def frame_rate(doc, t):
    """Use the displayed recording's frame grid, including across source cuts."""
    clip = clip_at(doc, t) if doc.get("clips") else None
    rate = (clip or {}).get("capture_fps") or doc.get("capture_fps") or doc.get("fps")
    return max(1., number(rate, 30.))


def frame_time(doc, t, source_time=None):
    """EditorTimelineTransportUtilities.snappedTimelineTime, preserving both endpoints."""
    t = clamp(number(t), 0., doc["duration"])
    interval = 1. / frame_rate(doc, t if source_time is None else source_time)
    if t <= interval / 2:
        return 0.
    if doc["duration"] - t <= interval / 2:
        return doc["duration"]
    return min(math.floor(t / interval + .5) * interval, doc["duration"])


def can_ripple(doc, item, t, left):
    """EditorTimelinePrimaryEditing.primaryRippleCandidate on a retimed cut."""
    before, after = t - item["start"], finish(item) - t
    removed, kept = (before, after) if left else (after, before)
    frame = 1. / frame_rate(doc, t)
    return removed > frame / 2 and kept >= frame


def update_title_span(item):
    """Match AnimationClip.updateTitleSpan, retaining the original phase after a split."""
    from .title_design import SCENES
    role = item["title_scene_id"]
    spec = SCENES.get(role)
    if spec is None and role != "studio":
        return
    end = item.get("in",0.) + item["duration"] * item.get("speed",1.)
    values = item.setdefault("properties", {})
    if spec is None or end > spec["duration"] + .000001:
        values["dogscTitleSpan"] = end
    else:
        values.pop("dogscTitleSpan",None)


def slice_item(item, start, end):
    """Return the portion in the old output interval [start,end)."""
    new = deepcopy(item)
    offset = start - item["start"]
    if item.get("type", "screen") in MEDIA_EFFECTS | {"screen","image","text"}:
        new["in"] = max(0.0, item.get("in", 0.0) + offset * item.get("speed", 1.0))
        if item.get("inserted_id") and "native_in" in item:
            new["native_in"] = max(0., item["native_in"] + offset * (item.get("native_rate") or 1.))
    new.update(start=start, duration=end - start)
    if new.get("title_scene_id") and new.get("type") == "motion":
        update_title_span(new)
    return new


def project_for_render(project):
    from engine.canvas_size import RenderProject, recording_geometry
    result = RenderProject(deepcopy({k:v for k,v in project.items()
                                    if k not in ("recordings", "assets", "shot_creation_lens")}))
    result.canvas_sources = getattr(project, "canvas_sources", None)
    if result.canvas_sources is None:
        result.canvas_sources = recording_geometry(project)
    # Timeline visibility is an editing preference. Audio mutes are separate.
    muted = set(result.get("muted_tracks", []))
    for e in result["effects"]:
        if track(e) in muted:
            e["muted"] = True
    for c in result["clips"]:
        if "screen" in muted:
            c["muted"] = True
        if "camera" in muted:
            c["style"]["camera_volume"] = 0
        if "system_audio" in muted:
            c["style"]["system_muted"] = True
        if "microphone" in muted:
            c["style"]["mic_muted"] = True
    return result


class LockedTimelineEdit(ValueError):
    """The requested transaction would change a protected row."""


class Document:
    def __init__(self, project):
        self.data = project
        layout(project)
        # EditorStore takes this fallback once at open. Deleting, pasting or
        # temporarily selecting another shot must not change new-shot defaults.
        from formats.optics import consistent_defaults
        self.opening_shot_effects = consistent_defaults(project) if "shot_creation_lens" not in project else {}
        self.position = 0.0
        self.selection = []
        self._selection_focus = None
        self.undo_stack = deque(maxlen=120)
        self.redo_stack = deque(maxlen=120)
        self.changed = lambda *args: None
        self.flush_text = lambda: None
        self.lock_notice = None
        self._warned_lock = None
        self.revision = 0
        self._gesture = None
        self._coalesce = None
        self.saved = deepcopy(project)

    @property
    def duration(self):
        return self.data["duration"]

    @property
    def dirty(self):
        # A track lock belongs to EditorTimelineInteractionState, and
        # visibility to EditorView. Neither makes a document dirty.
        return self.data != self.saved and self.data != (self.saved | {
            key:self.data[key] for key in ("locks","hidden") if key in self.data
        })

    def mark_saved(self):
        self.saved = deepcopy(self.data)

    def items(self, *, auxiliary=False):
        yield from self.data["clips"]
        yield from self.data["effects"]
        yield from self.data["markers"]
        if auxiliary:
            for key in AUXILIARY:
                yield from self.data.get(key, ())

    def lookup(self, item_id):
        return next((e for e in self.items(auxiliary=True) if e["id"] == item_id), None)

    def selected(self, editable=False):
        found = {e["id"]: e for e in self.items(auxiliary=True) if not editable or not self.locked(e)}
        return [found[k] for k in self.selection if k in found]

    def locked(self, item):
        # Older projects stored one switch per kind instead of per lane.
        locks = self.data["locks"]
        return track(item) in locks or lock_key(item) in locks

    def require_unlocked(self, items):
        from .track_locks import explanation
        for key in self.data["locks"]:
            if any(key in (track(e),lock_key(e)) for e in items):
                raise LockedTimelineEdit(explanation(key))

    def track_visibility(self, keys=(), *, hidden=False):
        """A manual switch overrides this lane throughout the editor session.

        Inserting a title/audio clip may temporarily reveal its own row as part
        of that edit. Preserve those undo records on all other rows.
        """
        def update(data):
            rows=data.setdefault("hidden",[])
            if not keys:
                rows.clear()
                return
            rows[:]=[k for k in rows if k not in keys]
            if hidden:
                rows.extend(keys)
        update(self.data)
        for history in (self.undo_stack,self.redo_stack):
            for _, entry in history:
                update(entry[0])

    def _reject_locked(self, before):
        if not before[0].get("locks"):
            return False
        from .track_locks import first_conflict, explanation
        conflict=first_conflict(before[0],self.data)
        if conflict is None:
            return False
        self._restore(before)
        message=explanation(conflict)
        if self.lock_notice is None:
            raise LockedTimelineEdit(message)
        if self._gesture is None or self._warned_lock is not self._gesture:
            self._warned_lock=self._gesture
            self.lock_notice(message)
        return True

    def choose(self, *items, focus=None):
        selection = list(dict.fromkeys(e["id"] if isinstance(e, dict) else e for e in items if e))
        if selection != self.selection:
            self.flush_text()
        self.selection = selection
        self._selection_focus=focus if focus in self.selection else None

    def selection_focus(self, selected=None):
        """EditorStore.selection is independent of group selection membership."""
        items=self.selected() if selected is None else selected
        return next((e for e in items if e["id"]==self._selection_focus),items[0] if items else None)

    def _snapshot(self):
        return deepcopy(self.data), self.selection[:], self.position

    def _restore(self, state):
        self.data, self.selection, self.position = state
        self._selection_focus=None
        self._coalesce = None

    def _signal(self, reason):
        self.revision += 1
        self.changed(reason)

    def _validate(self):
        valid = layout(self.data)
        self.position = clamp(self.position, 0.0, self.duration)
        self.selection = [s for s in self.selection if s in valid]

    @contextmanager
    def edit(self, name, merge=None, *, replacing=None):
        # The outgoing inspector may still have focus when a toolbar action
        # starts. Its draft needs its own undo step before this snapshot.
        self.flush_text()
        before = self._snapshot()
        try:
            yield
            if (self.data.get("recordings") or self.data.get("inserted_markers")) and before[0]["clips"] != self.data["clips"]:
                from .timeline_markers import refresh
                refresh(self.data)
            self._validate()
        except BaseException:
            self._restore(before)
            raise
        if before[0] == self.data or self._reject_locked(before):
            return
        if self._gesture is None:
            now = time.monotonic()
            if self.undo_stack and self.undo_stack[-1] is replacing:
                # A sequence of approved assistant edits belongs to one turn.
                # Retain its first snapshot only while it is still the latest edit.
                if self.undo_stack[-1][1][0] == self.data:
                    self.undo_stack.pop()
            elif not (
                merge and self._coalesce and self._coalesce[0] == merge and now - self._coalesce[1] < 0.85
            ):
                self.undo_stack.append((name, before))
            self._coalesce = (merge, now)
            self.redo_stack.clear()
        self._signal(name)

    def begin(self, name):
        if self._gesture is None:
            self.flush_text()
            self._gesture = (name, self._snapshot())

    def rewind_gesture(self):
        if self._gesture:
            self._restore(deepcopy(self._gesture[1]))

    def commit(self, cancel=False, *, replacing=None):
        if self._gesture is None:
            return
        entry, self._gesture = self._gesture, None
        self._coalesce = None
        self._warned_lock = None
        if cancel:
            self._restore(entry[1])
            self._signal("取消")
        elif self.data != entry[1][0]:
            if self._reject_locked(entry[1]):
                self._signal("取消")
                return
            # The second click of a parameter reset replaces the first rail
            # click, but only if that exact action is still at the top.
            if self.undo_stack and self.undo_stack[-1] is replacing:
                entry = self.undo_stack.pop()
            if replacing is None or self.data != entry[1][0]:
                self.undo_stack.append(entry)
            self.redo_stack.clear()
            self._signal(entry[0])

    def undo(self, redo=False):
        self.flush_text()
        self.commit()
        src, dst = (self.redo_stack, self.undo_stack) if redo else (self.undo_stack, self.redo_stack)
        if not src:
            return
        name, state = src.pop()
        dst.append((name, self._snapshot()))
        state[0]["locks"]=self.data["locks"][:]
        self._restore(state)
        self._signal("重做" if redo else "撤销")

    def _remap(self, spans):
        """Each output span is (old start, old end, new length) or a blank insert.
        Contiguous source intervals are joined first to avoid splitting one
        caption on every incidental edit boundary.
        """
        plan = []
        out = 0.0
        for a, b, size in spans:
            if size <= EPS:
                continue
            if a is not None and b - a > EPS:
                ratio = size / (b - a)
                if (
                    plan
                    and abs(plan[-1][1] - a) < EPS
                    and abs(plan[-1][3] - ratio) < EPS
                    and abs(plan[-1][2] + (a - plan[-1][0]) * ratio - out) < EPS
                ):
                    plan[-1][1] = b
                else:
                    plan.append([a, b, out, ratio])
            out += size
        for key in ("effects", "markers", *AUXILIARY):
            if key not in self.data:
                continue
            updated = []
            for e in self.data[key]:
                if not e.get("linked", True):
                    updated.append(e)
                    continue
                if self.locked(e):
                    # Test the actual effect of the ripple. Leaving a locked
                    # cue at its former time while moving the underlying
                    # footage would silently detach it from its source.
                    spans = [(a,b,dst,rate) for a,b,dst,rate in plan
                             if a < finish(e)+EPS and e["start"] < b-EPS]
                    if len(spans)==1:
                        a,b,dst,rate=spans[0]
                        if (abs(dst-a)<EPS and abs(rate-1)<EPS and a<=e["start"]+EPS
                                and b>=finish(e)-EPS):
                            updated.append(e)
                            continue
                point = key == "markers" or e["duration"] < EPS
                first = True
                for a, b, dst, factor in plan:
                    lo, hi = max(e["start"], a), min(finish(e), b)
                    if point:
                        if not (
                            a - EPS <= e["start"] < b - EPS
                            or abs(e["start"] - b) < EPS
                            and abs(b - self.duration) < EPS
                        ):
                            continue
                        lo = hi = e["start"]
                    elif hi - lo < EPS:
                        continue
                    # Only marker starts are source-linked. A single interval
                    # can cross cuts and keeps its authored output length.
                    item = deepcopy(e) if key == "markers" else slice_item(e, lo, hi)
                    item["start"] = dst + (lo - a) * factor
                    if key != "markers":
                        item["duration"] *= factor
                    if item["type"] in MEDIA_EFFECTS or (item.get("design") or {}).get("motion"):
                        item["speed"] = e.get("speed", 1.0) / factor
                    if key == "camera_motion":
                        enter = max(0.0, number(e.get("transition")))
                        leave = max(0.0, number(e.get("exit_transition")))
                        if enter:
                            p = clamp((lo - e["start"]) / enter, 0.0, 1.0)
                            item["enter_progress"] = p + (1 - p) * number(e.get("enter_progress"))
                            item["transition"] = max(0.0, min(hi, e["start"] + enter) - lo) * factor
                        if leave:
                            p = clamp((lo - finish(e) + leave) / leave, 0.0, 1.0)
                            item["exit_progress"] = p + (1 - p) * number(e.get("exit_progress"))
                            item["exit_transition"] = max(0.0, hi - max(lo, finish(e) - leave)) * factor
                    if not first:
                        item["id"] = uid()
                    updated.append(item)
                    first = False
            self.data[key] = updated

    def _cut(self, t):
        clips = self.data["clips"]
        for i, c in enumerate(clips):
            if t <= c["start"] + MIN_CLIP:
                return i
            if t < finish(c) - MIN_CLIP:
                left, right = slice_item(c, c["start"], t), slice_item(c, t, finish(c))
                right["id"] = uid()
                clips[i : i + 1] = [left, right]
                return i + 1
        return len(clips)

    def split_target(self, t=None, target=None):
        from .timeline_movement import TYPES,end
        t = frame_time(self.data,self.position) if t is None else t
        def within(item):
            if item.get("type")=="marker":return False
            if item.get("type")=="key":return t-item["start"]>=.05 and finish(item)-t>=.05
            if item.get("type") in TYPES:
                margin=.16 if item["type"]=="zoom" else .05-.0001
                return t-item["start"]>=margin and end(item)-t>=margin
            if track(item)=="screen":
                margin=1./frame_rate(self.data,self.position)
                return t-item["start"]>=margin and finish(item)-t>=margin
            margin = .01 if track(item) in ("screen_effects","blur","subtitle","text","motion","sticker","music","voiceover","sound") else MIN_CLIP
            return item["start"] + margin < t < finish(item) - margin
        if target is None:
            # EditorTimelineZoomTransport.canSplitCurrentTimelineSelectionAtPlayhead
            # edits only the focused authored clip. A primary focus resolves
            # against the picture at the playhead even in a mixed selection.
            focus=self.selection_focus()
            if focus and track(focus) not in ("screen","marker"):
                target=focus
        if not target:
            target = clip_at(self.data, t)
        if (
            not target
            or self.locked(target)
            or not within(target)
        ):
            return
        return target

    def split(self, t=None, target=None):
        from . import timeline_movement
        t = frame_time(self.data,self.position) if t is None else t
        target = self.split_target(t,target)
        if target is None:
            return
        if target.get("type") in timeline_movement.TYPES:
            return timeline_movement.split(self,target,t)
        with self.edit("分割"):
            if track(target) == "screen":
                idx = self._cut(t)
                self.choose(self.data["clips"][idx])
            else:
                if track(target)=="key":
                    target.setdefault("group_id",target["id"])
                    self.data["keys_managed"]=True
                    self.position=t
                right = slice_item(target, t, finish(target))
                target["duration"] = t - target["start"]
                right["id"] = uid()
                self.data[collection(target["type"])].append(right)
                self.choose(right)

    def delete(self):
        from . import timeline_movement
        selected=self.selected()
        self.require_unlocked(selected)
        ids = {e["id"] for e in selected}
        if not ids:
            return
        with self.edit("删除"):
            if any(track(e)=="key" for e in selected):self.data["keys_managed"]=True
            timeline_movement.restore_after_removal(self,selected)
            self.remove_markers(ids)
            for key in ("effects", *AUXILIARY):
                if key in self.data:
                    self.data[key] = [e for e in self.data[key] if e["id"] not in ids]
            keep = [c for c in self.data["clips"] if c["id"] not in ids]
            if len(keep) < len(self.data["clips"]):
                if not keep:
                    raise ValueError("请至少保留一个主画面片段。")
                self._remap([(c["start"], finish(c), c["duration"]) for c in keep])
                self.position = sum(clamp(self.position - c["start"], 0, c["duration"]) for c in keep)
                self.data["clips"] = keep
            self.choose()

    def cut_ranges(self, ranges):
        """Return the actual removed spans on the original output clock."""
        if "screen" in self.data["locks"]:
            return []
        ranges = [(a,b) for a,b in ranges or () if a < b]
        if not ranges:
            return []
        try:
            return self._cut_ranges(ranges)
        except LockedTimelineEdit:
            return []

    def _cut_ranges(self,ranges):
        removed = []
        revision = self.revision
        with self.edit("剪掉范围"):
            for a, b in ranges:
                self._cut(a)
                self._cut(b)
            kept = []
            for c in self.data["clips"]:
                start,stop = c["start"],finish(c)
                if not any(a - MIN_CLIP <= start and stop <= b + MIN_CLIP for a, b in ranges):
                    kept.append(c)
                elif removed and start <= removed[-1][1] + EPS:
                    removed[-1] = (removed[-1][0], max(stop, removed[-1][1]))
                else:
                    removed.append((start, stop))
            if not kept:
                raise ValueError("请至少保留一个主画面片段。")
            self._remap([(c["start"], finish(c), c["duration"]) for c in kept])
            self.position = sum(clamp(self.position - c["start"], 0.0, c["duration"]) for c in kept)
            self.data["clips"] = kept
            self.choose()
        return removed if revision != self.revision else []

    def trim(self, item, t, left, *, dragging=False):
        if not item or self.locked(item):
            return
        if item.get("type") == "marker" and item["duration"] <= EPS:
            return
        if item.get("type")=="key":
            from engine.keyboard_native import limits
            start,end=item["start"],finish(item)
            minimum=min(.05,end-start)
            lower,upper=limits(self.data,item)
            if not dragging and (not start<t<end or (end-t if left else t-start)+1e-9<minimum):return
            target=clamp(t,lower,end-minimum) if left else clamp(t,start+minimum,upper)
            if abs((start if left else end)-target)<1e-9:return
            with self.edit("修剪按键提示"):
                item.update(start=target if left else start,duration=end-target if left else target-start)
                self.data["keys_managed"]=True
                self.position=target
            return
        from . import timeline_movement
        if item.get("type") in timeline_movement.TYPES:
            start,end=item["start"],timeline_movement.end(item)
            if not dragging and item["type"]!="zoom" and (end-t if left else t-start)<.08:
                return
            if dragging or start+.01<t<end-.01:
                timeline_movement.edit(self,item,"left" if left else "right",t-(start if left else end))
            return
        overlay = track(item) in ("screen_effects","blur","subtitle","text","motion","sticker","music","voiceover","sound")
        minimum = min(.08,item["duration"]) if dragging and overlay else MIN_CLIP
        if item.get("type")=="video" and item.get("is_freeze") and not left:
            from .freeze import resize_overlay
            resize_overlay(self,item,max(minimum,t-item["start"]))
            return
        if not dragging and track(item) == "screen_effects" and not item["start"]+.01 < t < finish(item)-.01:
            return
        with self.edit("修剪"):
            a, b = item["start"], finish(item)
            speed = item.get("speed", 1.0)
            max_in = item.get("in", 0.0) / speed if speed else a
            if left:
                bound = a - max_in if track(item) == "screen" or item.get("type") in MEDIA_EFFECTS else 0.0
                a = clamp(t, bound if track(item) == "screen" else max(0.0, bound), b - minimum)
            else:
                bound = self.duration
                if item.get("source_duration") and speed:
                    bound = item["start"] + (item["source_duration"] - item.get("in", 0.0)) / speed
                    if track(item) != "screen":
                        bound = min(bound, self.duration)
                elif track(item) == "screen":
                    bound = a + 86400
                b = clamp(t, a + minimum, bound)
            if track(item) == "screen":
                old_a, old_b = item["start"], finish(item)
                self._remap(
                    [
                        (0.0, old_a, old_a),
                        (None, None, max(0.0, old_a - a)),
                        (max(a, old_a), min(b, old_b), min(b, old_b) - max(a, old_a)),
                        (None, None, max(0.0, b - old_b)),
                        (old_b, self.duration, self.duration - old_b),
                    ]
                )
            if item.get("type") == "marker":
                self.update_marker(item, start=a, duration=b-a)
            else:
                item.update(slice_item(item, a, b))

    def set_speed(self, item, value):
        if not item or self.locked(item) or not item["speed"]:
            return
        with self.edit("变速", ("speed", item["id"])):
            speed = clamp(value, 0.05, 100.0)
            d = item["duration"] * item["speed"] / speed
            if d < MIN_CLIP:
                raise ValueError("片段太短，无法应用此速度。")
            a, b = item["start"], finish(item)
            self._remap([(0.0, a, a), (a, b, d), (b, self.duration, self.duration - b)])
            item.update(speed=speed, duration=d)

    def insert(self, clips, t=None, effects=(), markers=(), auxiliary=None):
        if "screen" in self.data["locks"] or not clips:
            return
        with self.edit("插入"):
            t = self.position if t is None else clamp(t, 0.0, self.duration)
            index = self._cut(t)
            t = sum(c["duration"] for c in self.data["clips"][:index])
            add = deepcopy(list(clips))
            size = sum(c["duration"] for c in add)
            self._remap([(0.0, t, t), (None, None, size), (t, self.duration, self.duration - t)])
            for c in add:
                c["id"] = uid()
            self.data["clips"][index:index] = add
            extra = [(key, auxiliary[key]) for key in AUXILIARY if auxiliary and auxiliary.get(key)]
            for key, items in [("markers", markers), ("effects", effects), *extra]:
                for e in deepcopy(list(items)):
                    e["start"] += t
                    e["id"] = uid()
                    self.data.setdefault(key, []).append(e)
            self.position = t
            self.choose(*add)

    def freeze(self, t=None, duration=2.0):
        from .freeze import insert
        return insert(self,self.position if t is None else t,duration)

    def reorder(self, item, index):
        if self.locked(item):
            return
        with self.edit("移动片段"):
            clips = self.data["clips"]
            old = clips.index(item)
            clips.pop(old)
            clips.insert(clamp(index, 0, len(clips)), item)
            self._remap([(c["start"], finish(c), c["duration"]) for c in clips])
            self.choose(item)

    def merge(self, item):
        if not item or self.locked(item) or track(item) != "screen":
            return
        clips = self.data["clips"]
        i = clips.index(item)
        if i + 1 == len(clips):
            raise ValueError("右侧没有可合并片段。")
        other = clips[i + 1]
        if (
            any(
                item.get(k) != other.get(k)
                for k in (
                    "path",
                    "speed",
                    "crop",
                    "style",
                    "muted",
                    "volume",
                    "camera",
                    "microphone",
                    "system_audio",
                )
            )
            or abs(item["in"] + item["speed"] * item["duration"] - other["in"]) > 1e-4
        ):
            raise ValueError("仅能合并同一素材、设置相同且时间连续的切口。")
        with self.edit("合并切口"):
            item["duration"] += other["duration"]
            clips.pop(i + 1)
            self.choose(item)

    def add_effect(self, kind, start=None, duration=3.0, *, _reveal=False, **options):
        if self.locked({"type":kind,**options}):
            raise ValueError("此轨道已锁定。")
        marker = kind == "marker"
        t = self.position if start is None else start
        t = clamp(t, 0.0, self.duration if marker else max(0.0, self.duration - min(duration, 0.25)))
        with self.edit("添加"):
            e = dict(id=uid(), type=kind, start=t, duration=min(duration, self.duration - t))
            e.update(options)
            self.data.setdefault(collection(kind),[]).append(e)
            if marker:
                self.update_marker(e, start=t, duration=duration)
            if _reveal and self.data.get("hidden"):
                from .clip_placement import show_tracks
                show_tracks(self.data, [e])
            self.choose(e)
        return e

    def update_marker(self, item, **values):
        """Apply a ruler edit to all occurrences within the current transaction."""
        from .timeline_markers import edit_marker
        if self.locked(item):
            raise ValueError("此轨道已锁定。")
        edit_marker(self.data, item, **values)

    def remove_markers(self, ids):
        """Remove all occurrences and the imported source entry in one caller's edit."""
        sources = {m.get("source_marker_id") or m["id"] for m in self.data["markers"]
                   if m["id"] in ids}
        if not sources:
            return
        if "marker" in self.data["locks"]:
            raise ValueError("此轨道已锁定。")
        self.data["markers"] = [m for m in self.data["markers"]
                                if (m.get("source_marker_id") or m["id"]) not in sources]
        from .timeline_markers import forget
        forget(self.data, sources)

    def clear_markers(self):
        if "marker" in self.data["locks"]:
            raise ValueError("此轨道已锁定。")
        with self.edit("清除所有标记"):
            self.data["markers"].clear()
            self.data.pop("inserted_markers", None)
            for record in self.data.get("recordings",()):
                record["markers"]=[]
            self.choose()

    def copy_selection(self, targets=None):
        from .clip_placement import snapshot
        return snapshot(self, self.selected() if targets is None else targets)

    def paste(self, payload, t=None, *, duplicate=False, tolerance=0.0):
        from .clip_placement import paste
        return paste(self, payload, self.position if t is None else t,
                     duplicate=duplicate, tolerance=tolerance)

    def paste_attributes(self, source, keys, targets=None):
        if "copied" in source:
            from .clip_attributes import paste_attributes
            return paste_attributes(self,source,keys,targets)
        protected = {
            "id",
            "start",
            "duration",
            "in",
            "path",
            "source_duration",
            "type",
            "speed",
            "crop",
            "camera",
            "system_audio",
            "microphone",
            "pointer",
            "text",
            "second",
        }
        with self.edit("粘贴属性"):
            for item in self.selected(True) if targets is None else targets:
                if self.locked(item) or item.get("type") != source.get("type"):
                    continue
                for key in set(keys) - protected:
                    if key.startswith("style."):
                        k = key[6:]
                        if k in source.get("style", {}):
                            item["style"][k] = deepcopy(source["style"][k])
                    elif key in source:
                        item[key] = deepcopy(source[key])
