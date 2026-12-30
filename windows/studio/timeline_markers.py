"""Marker addresses from EditorTimelineRecordingMarkers and TimelineMap.

A source keeps a single mark. The ruler displays one occurrence per matching
half-open clip span. Only the start follows the source's playback rate.
"""
from __future__ import annotations

from .document import clamp, clip_at, number, uid


def key(item):
    return item.get("source_marker_id") or item["id"]


def display_name(item):
    """EditorRecordingMarker.label is localized when displayed, not on disk."""
    from .theme import tr
    if not item.get("implicit_name") and item.get("text"):
        return item["text"]
    return tr("标记 %d") % int(number(item.get("number"),1))


def progress_ticks(markers, duration, width):
    """EditorMonitorMarkTicks.path: coordinates in logical scrubber points."""
    if duration<=0:
        return ()
    extent=max(0,width-2)
    last=-3
    out=[]
    for mark in markers:
        x=int(extent*mark["start"]/duration+.5)
        if x-last>=3:
            out.append(x)
            last=x
    return tuple(out)


def length(item):
    return max(0., number(item.get("range_duration", item.get("duration"))))


def clip_range(item, limit):
    original = length(item)
    item["duration"] = min(original, max(0., limit - item["start"]))
    if item["duration"] < original:
        item["range_duration"] = original
    else:
        item.pop("range_duration", None)


def banks(data):
    for row in data.get("recordings", ()):
        if row.get("markers"):
            yield ("source_id", row["id"]), row["markers"]
    for ident, marks in data.get("inserted_markers", {}).items():
        if marks:
            yield ("inserted_id", ident), marks


def next_number(data):
    seen = {}
    for marks in (data["markers"], *(rows for _, rows in banks(data))):
        for mark in marks:
            ident = key(mark)
            pos = int(number(mark.get("number"), seen.get(ident, len(seen) + 1)))
            seen[ident] = max(seen.get(ident, 0), pos)
    highest = max(seen.values(), default=0)
    return highest + 1 if highest < 2**63 - 1 else len(seen) + 1


def forget(data, ids):
    for _, marks in banks(data):
        marks[:] = [m for m in marks if key(m) not in ids]


def source(clip):
    if clip.get("inserted_id"):
        return "inserted_id", clip["inserted_id"]
    if clip.get("source_id") and clip.get("speed"):
        return "source_id", clip["source_id"]
    return None


def clock(clip):
    return clip.get("native_in", clip["in"]), clip.get("native_rate") or clip["speed"] or 1.


def raw_marker(item, stamp):
    result = dict(item, id=key(item), start=stamp, duration=length(item))
    result.pop("range_duration", None)
    result.pop("source_marker_id", None)
    return result


def bind_recordings(data, clips=None):
    """Index capture markers that older Windows projects kept on the ruler.

    Resolve source clocks before a ripple. One occurrence can disappear while
    the underlying recording (and therefore the source marker) remains usable.
    """
    if not data.get("markers") and not any(r.get("markers") for r in data.get("recordings", ())):
        return
    from formats.common import PRIMARY
    from .recordings import raw_sources
    target = data["clips"] if clips is None else clips
    paths = {c["path"] for c in target if c.get("path") and not c.get("source_id")
             and not c.get("inserted_id") and c.get("speed")}
    if not paths:
        return
    known = {r["path"]: r for r in data.get("recordings", ())}
    for raw in raw_sources(data):
        path = raw["path"]
        if path not in paths or not raw.get("markers"):
            continue
        if path not in known:
            original = next(c for c in target if c.get("path") == path)
            if not known and not original.get("source_id"):
                raw["id"] = PRIMARY
            raw["has_audio"] = original.get("has_audio", False)
            known[path] = raw
            data.setdefault("recordings", []).append(raw)
        else:
            known[path]["markers"] = raw["markers"]
        for clip in target:
            if clip.get("path") == path and not clip.get("inserted_id") and clip.get("speed"):
                clip.setdefault("source_id", known[path]["id"])


def refresh(data, *, only=None, preferred=None):
    """Restore source occurrences after trim, paste, reorder or re-addressing.

    The IDs of existing occurrences stay stable where possible. The selected
    occurrence in a drag belongs to the destination clip even across clocks.
    """
    catalog = only if only is not None else dict(banks(data))
    if not catalog:
        return
    tracked = {key(raw) for rows in catalog.values() for raw in rows}
    previous, untouched = {}, []
    for mark in data["markers"]:
        ident = key(mark)
        if ident in tracked:
            previous.setdefault(ident, []).append(mark)
        else:
            untouched.append(mark)
    if preferred:
        moving, target = preferred
        previous[key(moving)].remove(moving)
    offset = 0.
    for clip in data["clips"]:
        origin, rate = clock(clip)
        for raw in catalog.get(source(clip), ()):
            local = (raw["start"] - origin) / rate
            if not 0 <= local < clip["duration"]:
                continue
            ident = key(raw)
            start = offset + local
            slots = previous.get(ident)
            if preferred and clip is target:
                item = moving
            elif slots:
                item = min(slots, key=lambda old: abs(old["start"] - start))
                slots.remove(item)
            else:
                item = {"id": uid()}
            item.pop("range_duration", None)
            item.pop("implicit_name", None)
            item.update(dict(raw, id=item["id"], source_marker_id=ident, start=start))
            untouched.append(item)
        offset += clip["duration"]
    data["markers"] = untouched


def edit_marker(data, item, *, start=None, duration=None, text=None):
    """Commit one source change inside the caller's undo transaction."""
    ident = key(item)
    if text is not None:
        name = str(text).strip()
        for marks in (data["markers"], *(rows for _, rows in banks(data))):
            for mark in marks:
                if key(mark) == ident:
                    mark["text"] = name or f"标记 {mark.get('number', 1)}"
                    if name:
                        mark.pop("implicit_name", None)
                    else:
                        mark["implicit_name"] = True
    if start is None and duration is None:
        return
    if duration is not None:
        item["duration"] = max(0., duration)
        item.pop("range_duration", None)
    if start is not None:
        item["start"] = clamp(start, 0., data["duration"])
    clip = clip_at(data, item["start"])
    address = source(clip) if clip else None
    forget(data, {ident})
    if not address:
        data["markers"] = [m for m in data["markers"] if m is item or key(m) != ident]
        return
    origin, rate = clock(clip)
    local = clamp(item["start"] - clip["start"], 0., max(0., clip["duration"] - 1e-8))
    raw = raw_marker(item, origin + local * rate)
    kind, value = address
    if kind == "inserted_id":
        data.setdefault("inserted_markers", {}).setdefault(value, []).append(raw)
    else:
        for record in data.get("recordings", ()):
            if record["id"] == value:
                record.setdefault("markers", []).append(raw)
                record["markers"].sort(key=lambda m: m["start"])
                break
    refresh(data, only={address: [raw]}, preferred=(item, clip))

