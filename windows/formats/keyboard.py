"""Compact source-clock keyboard exceptions for RecorderProject timelines."""
from __future__ import annotations

from engine.keyboard import SHORTCUTS, key_effects, recorded
from engine.style import resolved_style

from .common import number, unit, uuid_for


def read_keyboard(doc, timeline):
    values = timeline.get("keyboardHintStyle") or {}
    doc["style"].update(key_visible=bool(timeline.get("showsKeyboardHints")),
                        key_scale=number(values.get("scale"), 1., .5, 1.6),
                        key_opacity=unit(values.get("opacity"), 1.),
                        key_background_opacity=unit(values.get("backgroundOpacity"), .81))
    edits = timeline.get("keyboardEdits") or {}
    effects = key_effects(doc, windows=False, edits=edits)
    if effects or edits:
        doc["keys_managed"] = True
        doc["effects"].extend(effects)


def write_keyboard(doc, resources):
    style = resolved_style(doc)
    hints = [e for e in doc.get("effects", ()) if e.get("type") == "key" and e.get("activity") in SHORTCUTS]
    out = dict(showsKeyboardHints=bool(style["key_visible"]),
               keyboardHintStyle=dict(scale=number(style["key_scale"], 1., .5, 1.6),
                                      opacity=unit(style["key_opacity"], 1.),
                                      backgroundOpacity=unit(style["key_background_opacity"], .81)))
    if not hints and not doc.get("keys_managed"):
        return out
    edits = {}
    parts = {}
    for clip in doc["clips"]:
        rate = number(clip.get("speed"), 1.)
        if rate <= 0 or not clip.get("path"):
            continue
        ident = uuid_for(clip["id"])
        left, right = clip["start"], clip["start"]+clip["duration"]
        source = number(clip.get("in"))
        events = {}
        if resources.folder and clip.get("pointer"):
            local = clip | {"pointer": str(resources.source_path(clip["pointer"]))}
            events = {tick: dict(hidden=False, muted=False, removed=True) for _, tick, _ in recorded(local)}
        segments = []
        for i, hint in enumerate(hints):
            a, b = max(left, hint["start"]), min(right, hint["start"]+hint["duration"])
            if b <= a+1e-9:
                continue
            key = uuid_for(hint.get("id") or f"key-{i}")
            group = uuid_for(hint.get("group_id") or key)
            edit = dict(hidden=bool(hint.get("hidden")), muted=bool(hint.get("muted")),
                        removed=not hint.get("enabled", True))
            first, last = source+(a-left)*rate, source+(b-left)*rate
            segments.append(dict(id=key, group=group, activity=hint["activity"], start=first, end=last, edit=edit))
            for tick in hint.get("key_ticks") or ():
                tick = int(tick)
                if source*1e6 - .5 <= tick < (source+clip["duration"]*rate)*1e6:
                    events[tick] = dict(hidden=False, muted=False, removed=False, timingGroup=group)
        if events:
            edits[ident] = {str(k): v for k, v in sorted(events.items())}
        if segments:
            parts[ident] = sorted(segments, key=lambda p: p["start"])
    if edits or parts:
        out["keyboardEdits"] = dict(segments=edits, parts=parts)
    return out
