"""Anonymous typing events and the ten native shortcut activities.

Only timing and the KeyboardActivity enumeration are imported. The source JSONL
is read-only and never contributes a character, key code or edited text.
"""
from __future__ import annotations

import bisect
import json
import math
import uuid
from functools import lru_cache
from pathlib import Path

from .sync import intervals

SHORTCUTS = {"typing": "", "command": "", "copy": "C", "cut": "X", "paste": "V",
             "undo": "Z", "redo": "Z", "selectAll": "A", "find": "F", "save": "S"}
_NAMESPACE = uuid.UUID("31E828BB-0476-4883-A2A1-0EB54CAF81D6")


def marker_id(value):
    return str(uuid.uuid5(_NAMESPACE, str(value))).upper()


def activity_label(activity, windows=True):
    if activity == "typing":
        return "正在输入"
    if windows:
        return "Ctrl Y" if activity == "redo" else ("Ctrl " + SHORTCUTS.get(activity, "")).strip()
    return (("⇧ " if activity == "redo" else "") + "⌘ " + SHORTCUTS.get(activity, "")).strip()


@lru_cache(maxsize=16)
def _read(filename, size, modified):
    events = []
    with Path(filename).open("r", encoding="utf-8-sig", errors="replace") as records:
        for line in records:
            if "keyboardActivity" not in line:
                continue
            try:
                event = json.loads(line)
                activity = event.get("keyboardActivity")
                instant = float(event["time"])
                if activity in SHORTCUTS and math.isfinite(instant) and instant >= 0:
                    events.append((instant, activity))
            except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
                continue
    return sorted(events)


def has_recorded_activity(clip):
    """Return whether activity existed before the user trimmed this source."""
    filename=clip.get("pointer")
    if not filename or clip.get("inserted_id"):
        return False
    try:
        stats=Path(filename).stat()
        return bool(_read(str(filename),stats.st_size,stats.st_mtime_ns))
    except OSError:
        return False


def recorded(clip):
    """Yield project time, source tick and activity for one source occurrence."""
    filename = clip.get("pointer")
    speed = clip.get("speed", 1.)
    if not filename or speed <= 0 or clip.get("inserted_id"):
        return
    try:
        stats = Path(filename).stat()
        events = _read(str(filename), stats.st_size, stats.st_mtime_ns)
    except OSError:
        return
    seen = set()
    for a, b, first, rate in intervals(clip, "pointer"):
        index = bisect.bisect_left(events, (first-1e-10,))
        while index < len(events):
            stamp, activity = events[index]
            index += 1
            t = max(a, a + (stamp-first)/rate)
            if t >= b - 1e-10:
                break
            source = clip.get("in", 0.) + (t-clip["start"])*speed
            tick = round(source*1_000_000)
            if tick not in seen:
                seen.add(tick)
                yield t, tick, activity


def _hint(activity, start, end, key, group, edit, ticks, windows):
    return dict(type="key", id=key, start=start, duration=end-start, activity=activity,
                text=activity_label(activity, windows), group_id=group,
                hidden=bool(edit.get("hidden")), muted=bool(edit.get("muted")), key_ticks=ticks)


def key_effects(project: dict, *, windows=True, edits=None) -> list[dict]:
    """Build editable windows. Trim and rate changes operate on source clocks."""
    from .keyboard_native import resolve
    native=resolve(project,windows,edits)
    if native is not None:
        return native
    # Preserve readable portions of legacy projects with incomplete edit records.
    output = []
    edits = edits or {}
    seen_ids = set()
    for clip in project.get("clips", ()):
        speed = float(clip.get("speed", 1))
        if speed <= 0:
            continue
        segment = str(clip.get("id", "")).upper()
        start = clip["start"]
        stop = start + clip["duration"]
        raw = list(recorded(clip))
        overrides = (edits.get("segments") or {}).get(segment) or {}
        parts = (edits.get("parts") or {}).get(segment) or ()
        groups = {}
        previous = None
        for i, (instant, tick, activity) in enumerate(raw):
            edit = overrides.get(str(tick)) or overrides.get(tick) or {}
            if edit.get("timingGroup"):
                groups.setdefault(str(edit["timingGroup"]).upper(), []).append(tick)
            if edit.get("removed") or edit.get("timingGroup"):
                previous = None
                continue
            end = min(stop, instant + (1.25 if activity == "typing" else 1.05))
            if i+1 < len(raw):
                nxt, _, next_activity = raw[i+1]
                if activity == next_activity == "typing" and nxt-instant <= 1.8:
                    end = nxt
                else:
                    end = min(end, nxt)
            if end <= instant:
                continue
            if (previous and activity == previous["activity"] == "typing" and
                    abs(previous["start"]+previous["duration"]-instant) <= 1e-8 and
                    previous["hidden"] == bool(edit.get("hidden")) and previous["muted"] == bool(edit.get("muted"))):
                previous["duration"] = end - previous["start"]
                previous["key_ticks"].append(tick)
            else:
                key = marker_id(f"{segment}:{tick}")
                previous = _hint(activity, instant, end, key, key, edit, [tick], windows)
                output.append(previous)
                seen_ids.add(key)
        for part in parts:
            activity = part.get("activity")
            edit = part.get("edit") or {}
            if activity not in SHORTCUTS or edit.get("removed"):
                continue
            source_start = float(part["start"])
            source_end = float(part["end"])
            left = max(start, start + (source_start - clip.get("in", 0.))/speed)
            right = min(stop, start + (source_end - clip.get("in", 0.))/speed)
            if not math.isfinite(left+right) or left >= right:
                continue
            group = str(part.get("group") or marker_id(f"part:{segment}:{left}")).upper()
            key = str(part.get("id") or marker_id(f"{group}:{source_start}")).upper()
            if key in seen_ids:
                key = marker_id(f"{segment}:{key}")
            seen_ids.add(key)
            ticks = [tick for tick in groups.get(group, ()) if source_start <= tick/1e6 < source_end]
            output.append(_hint(activity, left, right, key, group, edit, ticks, windows))
    return sorted(output, key=lambda e: (e["start"], e["id"]))


def audible_keys(project):
    """Combine unmuted typing intervals for the interaction audio mixer."""
    hints = [e for e in project.get("effects", ()) if e.get("type") == "key" and e.get("activity")]
    if not project.get("keys_managed") and not hints:
        return None
    spans = sorted((e["start"], e["start"] + e["duration"]) for e in hints
                   if e["activity"] == "typing" and not e.get("muted") and e.get("enabled", True))
    merged = []
    for a, b in spans:
        if merged and merged[-1][1] >= a:
            merged[-1] = merged[-1][0], max(merged[-1][1], b)
        else:
            merged.append((a, b))
    return merged


def audible(merged, t):
    if merged is None:
        return True
    i = bisect.bisect_right(merged, (t+1e-9, math.inf))-1
    return i >= 0 and merged[i][1] > t+1e-9
