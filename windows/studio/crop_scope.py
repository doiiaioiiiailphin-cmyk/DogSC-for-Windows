"""The one-draft recording/segment and canvas decisions in EditorCropSession."""
from __future__ import annotations

from formats.common import FULL, PRIMARY, crop
from formats.project import SIDES
from formats.styles import RATIOS, custom_ratio, dimensions

from . import crop_geometry as geo
from .theme import tr


def _source_key(item):
    return item.get("source_id") or item.get("recording_id")


def _same_recording(clip, other):
    if other.get("inserted_id"):
        return False
    a, b = _source_key(clip), _source_key(other)
    if a and b:
        return a == b
    return all(clip.get(k) == other.get(k) for k in ("path", "camera", "pointer", "system_audio", "microphone"))


def _record(data, target):
    key = _source_key(target)
    sources = data.get("recordings") or []
    if key:
        return next((s for s in sources if s.get("id") == key), None)
    return next((s for s in sources if _same_recording(target, s)), None)


def _primary(data):
    return (next((s for s in data.get("recordings") or () if s["id"] == PRIMARY), None)
            or next((c for c in data["clips"] if not c.get("inserted_id") and c.get("path")), None)
            or data["clips"][0])


def target_for_source(data, current, source_id, now):
    if source_id is None:
        return current
    candidates = [c for c in data["clips"] if not c.get("inserted_id")
                  and (_source_key(c) or PRIMARY) == source_id]
    if current in candidates:
        return current
    return min(candidates, key=lambda c: min(abs(c["start"] - now),
                                            abs(c["start"] + c["duration"] - now)), default=None)


def _from_record(clip, record):
    return crop(record.get("crop")) if record else crop(clip.get("source_crop"))


def _aspect(data, size, box):
    name = data.get("ratio", "适应")
    if name == "自定义":
        w, h = custom_ratio(data.get("custom_ratio"), (data["width"], data["height"]))
        return w / h
    return RATIOS.get(name) or size[0] * box[2] / (size[1] * box[3])


class Draft:
    def __init__(self, data, clip, size):
        self.size = size
        self.ident = clip["id"]
        self.initial = crop(clip.get("crop"))
        name = data.get("ratio", "适应")
        self.captions = {}
        if name == "自定义":
            from .canvas_ratio import number
            width,height = custom_ratio(data.get("custom_ratio"), (data["width"], data["height"]))
            name = next((label for label, ratio in RATIOS.items()
                         if label in geo.ASPECTS and width/height == ratio), f"{width}:{height}")
            if name not in geo.ASPECTS:
                w,h = number(width),number(height)
                self.captions[name] = f"{w}:{h}" if width/height < 10 and len(w)+len(h) <= 6 else "自定义"
        self.aspect = "自由" if name == "适应" else name
        self.aspect_choices = geo.ASPECTS if self.aspect in geo.ASPECTS else (*geo.ASPECTS, self.aspect)
        self.selection = self.initial
        locked = geo.ratio_of(self.aspect, size)
        if locked and abs(self.initial[2] - self.initial[3] * locked) > 1e-10:
            width = min(self.initial[2], self.initial[3] * locked)
            minimum = max(geo.minimum(size[0]), geo.minimum(size[1]) * locked)
            self.selection = geo.fitted(locked, self.initial, max(width, minimum))
        self.number = data["clips"].index(clip) + 1
        self.inserted = bool(clip.get("inserted_id"))
        record = None if self.inserted else _record(data, clip)
        self.source = _from_record(clip, record)
        override = bool(clip.get("crop_override")) or self.source != self.initial
        self.segment_only = self.was_segment = self.inserted or override
        self.occurrences = 1 if self.inserted else sum(_same_recording(clip, c) for c in data["clips"])
        self.choice = self.occurrences > 1
        self.primary = not self.inserted and (record and record.get("id") == PRIMARY
                                              or _primary(data).get("path") == clip.get("path")
                                              and _source_key(clip) in (None, PRIMARY))
        self.natural = bool(self.primary and data.get("ratio", "适应") == "适应")
        self.initial_ratio = (_aspect(data, size, self.source) if self.primary else
                              data["width"] / max(1, data["height"]))
        ratio = size[0] * self.initial[2] / (size[1] * self.initial[3])
        self.follow = ((self.natural and not self.segment_only)
                       or (self.occurrences == len(data["clips"]) and not override
                           and abs(self.initial_ratio - ratio) < .003))
        self.name = (clip.get("inserted_name") if self.inserted else
                     tr("本项目录制") if self.primary else (record or {}).get("name")) or tr("本项目录制")
        self.previewing = False
        self.grid = True

    @property
    def can_follow(self):
        return not self.choice or not self.segment_only

    def apply(self, doc, box, *, spread=False):
        target = doc.lookup(self.ident)
        if not target or doc.locked(target):
            return
        box = crop(box)
        changed = self.segment_only != self.was_segment or box != self.initial
        title = "把片段裁切应用到整份录制" if spread else ("裁切此片段" if self.segment_only else "裁切屏幕")
        with doc.edit(tr(title)):
            if changed and self.segment_only:
                target.update(crop=list(box), crop_override=True)
            elif changed:
                recording = _record(doc.data, target)
                if recording:
                    recording["crop"] = list(box)
                for clip in doc.data["clips"]:
                    if not _same_recording(target, clip):
                        continue
                    customized = clip.get("crop_override") or crop(clip.get("crop")) != self.source
                    if spread or clip is target or not customized:
                        clip.pop("crop_override", None)
                        clip["crop"] = list(box)
                    if not recording:
                        clip["source_crop"] = list(box)
            self._frame(doc.data, box, changed)

    def _frame(self, data, box, changed):
        natural = self.natural and not self.segment_only
        name = data.get("ratio", "适应")
        custom = data.get("custom_ratio")
        update = changed and self.primary and not self.segment_only
        if self.can_follow and self.follow != natural:
            w, h = (box[2] * self.size[0], box[3] * self.size[1]) if self.follow else (self.initial_ratio, 1.)
            ratio = w / h
            old = _aspect(data, self.size, box) if natural else self.initial_ratio
            if abs(old - ratio) > .000001:
                update = True
                name = next((k for k, v in RATIOS.items() if abs(v - ratio) < .000001), "自定义")
                if name == "自定义":
                    data["custom_ratio"] = custom = [w, h]
        if not update:
            return
        if self.primary:
            sw, sh = self.size
            base = self.source if self.segment_only else box
        else:
            from .media import probe
            source = _primary(data)
            meta = probe(source["path"])
            sw, sh = meta["width"], meta["height"]
            base = source.get("crop") if "start" not in source else source.get("source_crop", FULL)
        canvas = dict(crop=base, aspectRatio=name, customAspectRatio=custom)
        side = (data.get("export_settings") or {}).get("side", 0)
        w, h = dimensions(canvas, {"resolution": SIDES.get(side)}, sw, sh)
        data.update(ratio=name, width=w, height=h)


def inherit(doc, clip):
    if not clip or doc.locked(clip):
        return
    record = None if clip.get("inserted_id") else _record(doc.data, clip)
    with doc.edit(tr("恢复片段裁切继承")):
        clip["crop"] = _from_record(clip, record)
        clip.pop("crop_override", None)


def spread(doc, clip):
    if not clip or doc.locked(clip) or clip.get("inserted_id") or not clip.get("crop_override"):
        return
    from .media import probe
    source = probe(clip["path"])
    draft = Draft(doc.data, clip, (source["width"], source["height"]))
    draft.segment_only = False
    draft.follow = draft.natural
    draft.apply(doc, clip["crop"], spread=True)

