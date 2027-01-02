"""Bind the editor's actual lanes and output clock to DogSC's Swift overlay."""
from __future__ import annotations

from functools import lru_cache
import json
import math
from pathlib import Path
import time
from uuid import uuid4

from PySide6.QtCore import QObject, QRectF, Qt, QTimer
from PySide6.QtGui import QFont, QFontMetricsF
from PySide6.QtWidgets import QWidget

from engine.native_agent import AgentTimeline
from ui_motion import reduced
from .agent_layers import render
from .document import finish, track
from .theme import font, ink, tr


@lru_cache(maxsize=1)
def metrics():
    return json.loads(Path(__file__).with_name("agent_metrics.json").read_bytes())


def _sizes(table):
    sizes = table["sizes"]
    if ink.language != "en":
        return sizes
    # The earlier AppKit survey predates these three English tags. Measure
    # the rendered face at its actual 2x backing scale until a survey exists.
    face = font(21, bold=True, mono=True)
    face.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    face.setStyleStrategy(QFont.StyleStrategy.PreferAntialias)
    fm = QFontMetricsF(face)
    values = sizes.copy()
    for name in ("已添加标记", "查看鼠标轨迹", "预览动效"):
        text = "AI · " + tr(name)
        values.setdefault("@"+text, [fm.horizontalAdvance(text)/2., 13.])
    return values


def selection(item):
    lane = track(item)
    kind = {"screen": "primarySegment", "zoom": "zoom", "tilt": "screenMotion",
            "camera": "cameraMotion", "subtitle": "subtitle", "music": "audioClip",
            "voiceover": "audioClip", "sound": "audioClip", "screen_effects": "screenEffect",
            "blur": "mosaic", "motion": "animation"}.get(lane)
    if not kind:
        kind = "videoClip" if item.get("type") == "video" else "sticker"
    return [kind, str(item["id"])]


def view(timeline):
    # The canvas starts at the label boundary. The timeline media axis is
    # inset within it. The bottom overview has its own unzoomed axis.
    t = timeline
    w, h = max(3.,t.width()-t.gutter), max(1.,t.height()-t.overview_height)
    ruler = 50.-4*t.compression
    primary = None
    subtitle = None
    tracks = []
    top = ruler - t.scroll_y
    for row in t._layout_rows():
        key = row.key
        if key == "screen":
            primary = top, row.size
        elif not row.collapsed and not row.more and key not in {"key", "cursor", "camera_sync"}:
            if key == "subtitle" and subtitle is None:
                subtitle = row.size
            kind = {"zoom":"zoom", "tilt":"screenMotion", "camera":"cameraMotion",
                    "subtitle":"subtitles"}.get(key, "post")
            tracks.append(dict(kind=kind, top=top, height=row.size,
                               rows=[[selection(item) for item in row.items if "id" in item]]))
        top += row.size
    if primary is None:
        return None
    return dict(revision=t.doc.revision, duration=t.duration, width=w, height=h,
                documentWidth=t.duration*t.pps, offset=t.scroll*t.pps-(t.left-t.gutter),
                overviewWidth=t.span, ruler=ruler, primaryTop=primary[0], primaryHeight=primary[1],
                subtitleHeight=subtitle, waveformOnly=bool(t.show_wave), tracks=tracks,
                segments=[[c["start"], finish(c)] for c in t.doc.data["clips"]],
                dark=ink.dark, reduced=reduced(), scale=t.devicePixelRatioF())


class Feedback(QObject):
    """Owned by the timeline. No interception of mouse, focus, or keyboard."""
    def __init__(self, timeline):
        super().__init__(timeline)
        self.timeline = timeline
        self.session = AgentTimeline()
        self.destroyed.connect(self.session.close)
        self.frame = {}
        self._state = None
        self._document = timeline.doc
        self._suspended = False
        self._pulse = None
        self._hide_overview = False
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._tick)

    def _context(self):
        t = self.timeline
        return (t.doc.revision, t.width(), t.height(), t.gutter, t.compression, t.scroll_y,
                t.scroll, t.zoom, t.show_wave, t._all_layers, tuple(sorted(t.folded)),
                tuple(sorted(t.doc.data.get("hidden", ()))), t.devicePixelRatioF(),
                reduced(), ink.dark, ink.language)

    def _blocked(self):
        t = self.timeline
        return bool(t.drag or t.primary_draft or t.drop_target or t.doc._gesture or not t.isVisible())

    def _schedule(self, now):
        self._timer.stop()
        at = self.frame.get("next")
        animating = self.frame.get("until", 0) > now
        if self._pulse and self.frame.get("survey") and not reduced():
            table = metrics()
            animating |= (now-self._pulse[1])*table["hz"] < len(table["pulse"])-1
        if animating:
            screen = self.timeline.screen()
            rate = screen.refreshRate() if screen is not None else 60.
            at = min(at or math.inf, now+1/max(60., rate))
        if at is not None:
            self._timer.start(max(1, math.ceil((at-time.monotonic())*1000)))

    def _tick(self):
        if self._document is not self.timeline.doc:
            self.clear()
            return
        self.step()

    def step(self, *, redraw=True, **event):
        t = self.timeline
        now = time.monotonic()
        state = self._context()
        if self._document is not t.doc:
            self._document = t.doc
            self._state = None
            event["clear"] = True
        if not self._state or state[-1]!=self._state[-1]:
            table = metrics()
            event["labels"] = {k: tr(k) for k in table["keys"]}
            event["sizes"] = _sizes(table)
        if self._state != state or "work" in event:
            geometry = view(t)
            if geometry is None:
                return {}
            event["view"] = geometry
        self._state = state
        self._suspended = self._blocked()
        self.frame = self.session.step(now, suspended=self._suspended, **event)
        survey = self.frame.get("survey")
        if not survey or self._hide_overview:
            self._pulse = None
        elif self._pulse is None or survey != self._pulse[0]:
            self._pulse = survey, now
        self._schedule(now)
        if redraw:
            t.update()
        return self.frame

    def clear(self):
        self._hide_overview = False
        self.step(clear=True)

    def finish(self):
        self._hide_overview = True
        self._pulse = None
        self.timeline.update()

    def paint(self, p):
        t = self.timeline
        if self._document is not t.doc:
            self.step(clear=True, redraw=False)
            return
        if self._state != self._context() or self._suspended != self._blocked():
            self.step(redraw=False)
        if self._suspended:
            return
        viewport = QRectF(t.gutter, 0, t.width()-t.gutter, t.height()-t.overview_height)
        render(p, self.frame.get("layers", ()), viewport, t.devicePixelRatioF())
        if self._hide_overview or (not self.frame.get("marks") and not self._pulse):
            return
        p.save()
        try:
            p.translate(t.left, t.height()-(t.overview_height+15)/2)
            p.setPen(Qt.PenStyle.NoPen)
            from PySide6.QtGui import QColor
            p.setBrush(QColor(ink.focus))
            for x, y, w, h, radius, alpha in self.frame.get("marks", ()):
                p.setOpacity(alpha)
                p.drawRoundedRect(QRectF(x,y,w,h),radius,radius)
            if self._pulse:
                table = metrics()
                samples = table["pulse"]
                i = round(max(0.,time.monotonic()-self._pulse[1])*table["hz"])
                amount = 1. if reduced() else samples[min(i,len(samples)-1)]
                p.setOpacity(1.-.55*amount)
                p.drawRoundedRect(QRectF(0,12.5,t.span,2.5),1.25,1.25)
        finally:
            p.restore()


def feedback(editor):
    t = getattr(editor, "timeline", None)
    if not isinstance(t, QWidget) or not hasattr(t, "_layout_rows") or t.doc is not editor.doc:
        return None
    if not hasattr(t, "_agent_feedback"):
        t._agent_feedback = Feedback(t)
    return t._agent_feedback

# Timings pass through the same Swift validation and projection regardless
# of whether the operation was a local shortcut or an enabled bridge call.
CAPTION = {"subtitles.set", "subtitles.updateText", "subtitles.alignToSpeech", "subtitles.fromWords"}
CLIPS = {"timeline.inspect", "timeline.remove", "html.update", "timeline.update"}
ADD = {"timeline.addAudio", "timeline.addVideo", "timeline.addSticker", "timeline.insertBlack",
       "html.create", "title.place", "sound.create", "zoom.add", "motion3d.add", "highlight.add"}
LISTEN = {"audio.transcribe", "audio.analyzeEdits", "audio.prepare", "audio.export"}
CHECK = {"canvas.review", "canvas.snapshot", "audio.previewCuts"}
WORK = CAPTION | CLIPS | ADD | LISTEN | CHECK | {
    "timeline.cut", "subtitles.get", "marker.add", "pointer.events", "html.preview"}


def _range(value):
    a = value["start"]
    b = value.get("end")
    if b is None:
        b = a + value.get("duration", 0.)
    return [a, b]


def _valid(rows, duration):
    try:
        result = [_range(item) if isinstance(item, dict) else list(item) for item in rows]
        if all(isinstance(a,(int,float)) and isinstance(b,(int,float)) and
               0 <= a <= b <= duration+.001 for a,b in result):
            return sorted(result, key=lambda x:x[0])
    except (KeyError, TypeError, ValueError, OverflowError):
        pass
    return []


def _ids(params):
    ids = params.get("ids")
    if ids is None:
        ids = [p.get("id") for p in params.get("changes") or [] if isinstance(p,dict)] \
              if isinstance(params.get("changes"),list) else [params.get("id")]
    return {k for k in ids if isinstance(k,str)} if isinstance(ids,list) else set()


def _clips(doc, ids=None):
    # Pair positions with the exact item used by timeline hit testing.
    from .timeline_movement import TYPES, end
    rows = []
    for e in doc.items(auxiliary=True):
        if (ids is not None and e["id"] not in ids) or track(e)=="marker":
            continue
        right = end(e) if e.get("type") in TYPES else finish(e)
        rows.append(([e["start"], right], selection(e)))
    return sorted(rows, key=lambda x:x[0][0])


def _deleted(rows, duration):
    removed = [r for r,sel in rows if sel[0]=="primarySegment"]
    def shifted(t):
        delta = sum(max(0., min(end-start,t-start)) for start,end in removed)
        return max(0., min(duration,t-delta))
    return [[shifted(a),shifted(b)] for (a,b),sel in rows]


def _metadata(method, params, result):
    # Feed the original report(), stepTime() and stepDetail() only the
    # scalar fields they consume. Exclude image bytes, project files and
    # lengthy transcripts. No chat content leaves this process.
    inputs = {key:params[key] for key in ("start","end","duration","name","kind","style","topic")
              if isinstance(params.get(key),(int,float,str))}
    if method=="subtitles.style":
        inputs = dict.fromkeys(params, True)
    if method=="media.import" and isinstance(params.get("paths"), list):
        inputs["paths"] = [v for v in params["paths"][:3] if isinstance(v,str)]
    values = {k:result[k] for k in ("added","reused","analysisReused","alreadyPlaced","unchanged",
                                    "duration","start","time","count","available")
              if isinstance(result.get(k),(int,float))}
    if method.startswith("video.export") and isinstance(result.get("state"), str):
        values["state"] = result["state"]
    if method=="canvas.snapshot":
        values["time"] = result.get("requestedTime",values.get("time",params.get("time",0)))
    if "frames" in result:
        values["available"] = sum(not f.get("unavailable") for f in result["frames"])
    for key,value in (("count","cues"),("removed","appliedRanges"),("removed","removed")):
        if isinstance(result.get(value),list):
            values[key] = len(result[value])
    if isinstance(result.get("removed"),int):
        values["removed"]=result["removed"]
    if method=="audio.transcribe":
        phrases = result.get("phrases") or result.get("segments") or []
        values["phrases"] = [0]*len(phrases)
    return [method, json.dumps([inputs,values],ensure_ascii=False,separators=(",",":"))]


class Activity:
    """Keep each operation tied to its own *input* revision, never a playhead."""
    def __init__(self, host, turn, method, params):
        self.host, self.doc, self.method = host, host.timeline.doc, method
        self.params = params
        self.input_duration = self.doc.duration
        self.call = str(uuid4())
        self.targets, self.spans, self.receipts = [], [], []
        self.ids = _ids(params)
        self.before = []
        self.known = set()
        self.last = {}
        self.finished = False
        self.processed = 0
        self.record = dict(turn=turn, call=self.call, method=method, duration=self.input_duration,
                           revision=self.doc.revision)
        self.survey = method=="timeline.get" or (method=="timeline.inspect" and
                       "ids" not in params and "id" not in params)
        if self.survey or method not in WORK:
            return
        self._send("started")
        if method in CLIPS and self.ids:
            self.before = _clips(self.doc, self.ids)
        if method in ADD or method in CAPTION:
            self.known = {e["id"] for e in self.doc.items(auxiliary=True)}
        if method=="canvas.snapshot":
            self.resolve([[params.get("time",0)]*2])
        elif method=="pointer.events":
            self.resolve([[params.get("from", 0.), params.get("to", self.input_duration)]])
        elif method=="subtitles.get":
            self.resolve([e for e in self.doc.data["effects"] if e.get("type")=="subtitle"])
        elif method in LISTEN:
            start = params.get("start", 0)
            self.resolve([[start, params.get("end", self.input_duration)]])
        elif method in {"audio.previewCuts","timeline.cut"}:
            self.resolve(params.get("ranges") or [params])
        elif method in CLIPS and len(self.before)==len(self.ids):
            self.resolve([r for r,sel in self.before], [s for r,s in self.before])
        elif method in CAPTION:
            if params.get("cues"):
                self.resolve(params["cues"])
            elif params.get("type")=="subtitle" and "start" in params:
                self.resolve([params])
            elif method in {"subtitles.alignToSpeech", "subtitles.updateText"}:
                self.resolve([e for e in self.doc.data["effects"] if e.get("type")=="subtitle"
                              and (not self.ids or e["id"] in self.ids)])

    def progress(self, fraction):
        if self.finished or self.method not in ("canvas.review", "html.preview"):
            return
        times = self.params.get("times", [0.])
        if not isinstance(times, list) or not 0. < fraction <= 1.:
            return
        total = round(len(times) * fraction)
        while self.processed < total:
            stamp = times[self.processed]
            self.processed += 1
            if not isinstance(stamp, (int, float)) or not math.isfinite(stamp) or stamp < 0:
                continue
            if self.method == "canvas.review":
                if stamp < self.input_duration:
                    self.spans = sorted(self.spans + [[stamp, stamp]])
                    self._send("resolved", reviewedTime=stamp)
            else:
                matches = []
                for item in self.doc.items():
                    if not item.get("html_path") or item["html_path"] != self.params.get("path"):
                        continue
                    speed = item.get("speed", 1.)
                    if speed <= 0:
                        continue
                    offset = (stamp - item.get("in", 0.)) / speed
                    if 0 <= offset < item["duration"]:
                        matches.append((item["start"] + offset, selection(item)))
                matches.sort(key=lambda pair:pair[0])
                self.resolve([[t,t] for t,_ in matches], [target for _,target in matches])

    def _send(self, phase, metadata=None, **extra):
        if self.host.timeline.doc is not self.doc or self.input_duration<=0:
            return
        event = dict(self.record, phase=phase, spans=self.spans, targets=self.targets)
        self.last = self.host.step(work=event | extra,metadata=metadata)

    def resolve(self, rows, targets=()):
        spans = _valid(rows, self.input_duration)
        if not spans or spans==self.spans and self.targets==list(targets):
            return
        self.spans = spans
        self.targets = list(targets)
        self._send("resolved")

    def finish(self, response=None, phase="succeeded"):
        if self.finished:
            return
        self.finished = True
        if self.host.timeline.doc is not self.doc:
            return
        method = self.method
        result = response if isinstance(response, dict) else {}
        if result.get("applied") is False:
            phase = "cancelled"
        meta = _metadata(method,self.params,result) if phase=="succeeded" and response is not None else None
        if self.survey:
            if phase == "succeeded":
                self.last = self.host.step(survey=self.call,metadata=meta)
            return
        if method not in WORK:
            if meta:
                self.last = self.host.step(metadata=meta)
            return
        extra = {}
        changed = self.record["revision"] != self.doc.revision
        if phase == "succeeded":
            if method=="audio.previewCuts":
                self.resolve(result.get("ranges", ()))
            elif method=="canvas.review" and result.get("frames"):
                self.resolve([[f.get("requestedTime", f.get("time"))]*2 for f in result["frames"]])
            elif method=="marker.add" and result.get("added") and result.get("marker"):
                spans = _valid([result["marker"]], self.input_duration)
                if spans:
                    self.spans = extra["commit"] = spans
            elif method=="audio.transcribe" and result.get("page"):
                page = result["page"]
                if isinstance(page,dict):
                    self.resolve([page])
            elif changed and method=="timeline.cut":
                actual = result.get("appliedRanges") or self.receipts
                cuts = _valid(actual, self.input_duration)
                if cuts:
                    if not self.spans:
                        self.resolve(cuts)
                    extra["removed"] = cuts
            elif changed and method in CAPTION:
                cues = result.get("cues")
                if not cues:
                    cues = [e for e in self.doc.data["effects"] if e.get("type")=="subtitle" and
                            (e["id"] not in self.known or method!="subtitles.set"
                             or bool(self.params.get("cues")))]
                spans = _valid(cues,self.doc.duration)
                if spans:
                    self.resolve(spans)
                    extra["commit"] = spans
            elif changed and method=="timeline.remove" and self.before:
                extra["commit"] = _deleted(self.before, self.doc.duration)
                self.targets = []
            elif changed and method in ADD | {"timeline.update", "html.update"}:
                ids = _ids(result)
                if not ids:
                    ids = self.ids if method not in ADD else {
                        e["id"] for e in self.doc.items(auxiliary=True) if e["id"] not in self.known}
                    if method=="timeline.insertBlack" and self.doc.selection:
                        ids = set(self.doc.selection)
                if ids:
                    rows = _clips(self.doc, ids)
                    positions = _valid([r for r,sel in rows], self.doc.duration)
                    if positions and len(positions)==len(ids):
                        self.targets = [s for r,s in rows]
                        extra["commit"] = positions
        self._send(phase, metadata=meta, **extra)

    @property
    def seek(self):
        return self.last.get("seek")


class Turn:
    def __init__(self, editor):
        self.editor = editor
        self.key = str(uuid4())
        self.active = None

    def begin(self, method, params=None):
        host = feedback(self.editor)
        if host is None:
            return
        if self.active:
            self.active.finish(phase="cancelled")
        self.active = Activity(host, self.key, method, params or {})

    def complete(self, result=None, phase="succeeded"):
        action, self.active = self.active, None
        if action:
            action.finish(result, phase)
        return action

    def stop(self):
        self.complete(phase="cancelled")
        self.reset()

    def reset(self):
        host = getattr(getattr(self.editor,"timeline",None),"_agent_feedback",None)
        if host is not None:
            host.clear()

    def finish(self):
        host = getattr(getattr(self.editor,"timeline",None),"_agent_feedback",None)
        if host is not None:
            host.finish()
