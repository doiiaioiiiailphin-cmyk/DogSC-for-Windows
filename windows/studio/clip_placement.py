"""Qt ownership of EditorEffectTransfer's immutable, project-local clip snapshots."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path

from engine.native_transfer import place, edit as native_edit
from formats.common import uuid_for
from .document import collection, frame_rate, number, track
from .timeline_transfer import Projection, _check_locks
from .theme import tr


# Use the actual v28 track rather than a file extension: the same overlay can
# be backed by a title card, movie, HTML animation or a regular sticker.
_TRACKS = {
    "zoomClips": "zoom", "screenMotionClips": "screenMotion",
    "cameraMotionClips": "cameraMotion", "screenEffectClips": "screenEffect",
    "mosaicClips": "mosaic", "stickerClips": "sticker", "animationClips": "animation",
    "audioClips": "audioClip", "subtitleCues": "subtitle", "videoClips": "videoClip",
}
_STALE = "所选片段已改变，请重新选择。"


def _roles(packet):
    lookup = {item["id"]: role for field, role in _TRACKS.items() for item in packet.timeline.get(field, ())}
    lookup.update((item["id"], "primarySegment") for item in packet.timeline["sourceSequence"]["segments"])
    return lookup


def snapshot(doc, targets):
    """Copy only explicit selections. Swift packs runs and orders layers."""
    doc.commit()
    packet = Projection(doc.data)
    lookup = _roles(packet)
    selection = []
    for item in targets:
        key = uuid_for(item["id"])
        if key not in lookup:
            raise ValueError(tr(_STALE))
        selection.append({lookup[key]: {"_0": key}})
    if not selection:
        raise ValueError(tr(_STALE))
    try:
        primary = len(selection) == 1 and "primarySegment" in selection[0]
        result = place(packet.timeline, list(packet.sources.values()), selection=selection,
                       project=packet.project if primary else None)
    except ValueError as error:
        raise ValueError(tr(str(error))) from error
    clips, items = [], []
    for key in result["ids"]:
        target = clips if lookup[key] == "primarySegment" else items
        target.append(deepcopy(packet.by_id[key]))
    payload = dict(project=doc.data.get("id"), copied=result["copied"], end=result["endTime"],
                   clips=clips, items=items, durations={k: s["duration"] for k, s in packet.sources.items()})
    payload["groups"] = result.get("groups", [])
    if len(result["ids"]) == 1:
        payload["role"] = lookup[result["ids"][0]]
    if len(clips) == 1 and not items:
        # Paste attributes uses the appearance at copy time. Ordinary paste
        # continues to inherit the project for fields the segment didn't set.
        from engine.style import resolved_style
        payload["appearance"] = deepcopy(resolved_style(doc.data, clips[0]))
        payload["assets"] = packet.reverse.copy()
    return payload


def attribute_source(payload):
    if not payload:
        return None
    items = payload.get("clips", []) + payload.get("items", [])
    if len(items) != 1:
        return None
    item = deepcopy(items[0])
    if payload.get("appearance") is not None:
        item["style"] = deepcopy(payload["appearance"])
    return item


def _register(packet, originals, reply):
    """Restore host-owned media, adopting fresh Swift group and attachment IDs."""
    ids = reply["ids"]
    if len(ids) != len(originals) or not set(ids).isdisjoint(packet.by_id) or len(set(ids)) != len(ids):
        raise ValueError(tr(_STALE))
    copied = {}
    for key, original in zip(ids, originals, strict=True):
        row = deepcopy(original)
        row["id"] = key
        # Pasting one half of a movement breaks that link. A copied pair gets
        # a fresh shared group when the motion rows are projected back.
        row.pop("group_id", None)
        copied[key] = row
    result = reply["timeline"]
    overrides = result.get("primarySegmentAudioOverrides", ())
    sounds = dict(zip(overrides[::2], overrides[1::2], strict=True))
    sounds.update((v["id"], v) for v in result.get("videoClips", ()))
    for key, row in sounds.items():
        detached = (row.get("videoAudio") or {}).get("detached")
        if key in copied and detached:
            copied[key]["audio_group"] = detached["_0"]
    for audio in result.get("audioClips", ()):
        key = audio["id"]
        if key in copied and audio.get("videoOrigin"):
            copied[key].setdefault("video_origin", {})["group"] = audio["videoOrigin"]["group"]
    packet.by_id.update(copied)
    return copied


def show_tracks(data, items):
    keys = {track(item) for item in items}
    for lane in ({"sticker", "motion"}, {"music", "voiceover", "sound"}, {"blur", "screen_effects"}):
        if keys.intersection(lane):
            keys.update(lane)
    data["hidden"][:] = [key for key in data["hidden"] if key not in keys]


def _append_timed(doc, packet, result, inserted):
    """Untouched sparse styles must not turn into explicit defaults on paste."""
    from formats.effects import _read_motion
    from formats.optics import read_tracks

    def motions(timeline):
        yield from _read_motion(timeline.get("zoomClips", ()), "zoom")
        yield from _read_motion(timeline.get("screenMotionClips", ()), "tilt")
        yield from read_tracks(timeline)["camera_motion"]

    for field in _TRACKS:
        for row in result.get(field, ()):
            item = inserted.get(row["id"])
            if item is None:
                continue
            item["start"] = (row.get("timing") or row)["startTime"]
            if "layerIndex" in row:
                item["layer"] = row["layerIndex"]
            if "lane" in row:
                item["lane"] = row["lane"]
    # finishPlacement fits the new motion and its predecessor. Compare the
    # original occurrence before/after so an unrelated paste cannot set its
    # inherited style or override an untouched transition.
    if any(track(item) in ("zoom", "tilt", "camera") for item in inserted.values()):
        old = {item["id"]: item for item in motions(packet.timeline)}
        for motion in motions(result):
            before = old.get(motion["id"], {})
            item = packet.by_id.get(motion["id"])
            if item is None:
                continue
            for field in ("duration", "exit_transition", "preferred_enter", "preferred_exit", "group_id"):
                if field in motion and before.get(field) != motion[field]:
                    item[field] = motion[field]
    for item in inserted.values():
        doc.data.setdefault(collection(item["type"]), []).append(item)


def paste(doc, payload, at, *, duplicate=False, tolerance=0.):
    """Resolve placement and destination locks before committing a single undo."""
    if not payload or not payload.get("copied"):
        return
    doc.commit()
    if payload["clips"] and payload["project"] != doc.data.get("id"):
        raise ValueError(tr("请在原项目内粘贴主轨道片段；跨项目请使用“导入录屏项目”。"))
    for item in payload["items"]:
        if item.get("type") == "image" and not item.get("design") and not Path(item.get("path") or "").is_file():
            raise ValueError(tr("复制的贴图源文件已不可用，请重新复制该贴图。"))
    packet = Projection(doc.data)
    sources = {sid: row["duration"] for sid, row in packet.sources.items()}
    if payload["clips"]:
        for sid, duration in payload["durations"].items():
            sources[sid] = max(duration, sources.get(sid, 0.))
    clocks = [dict(id=key, duration=duration) for key, duration in sources.items()]
    camera = any(c.get("camera") for k in ("clips", "recordings") for c in doc.data.get(k, ()))
    try:
        reply = place(packet.timeline, clocks, copied=payload["copied"], duplicate=duplicate,
                      proposedTime=payload["end"] if duplicate else at, outputDuration=doc.duration,
                      transition=number(doc.data["style"].get("default_zoom_transition"), .7),
                      frameDuration=1 / frame_rate(doc.data, doc.position), tolerance=tolerance,
                      hasCamera=camera)
    except ValueError as error:
        raise ValueError(tr(str(error))) from error
    result = reply["timeline"]
    if locks := doc.data["locks"]:
        before = native_edit(packet.timeline, list(packet.sources.values()), "baseline")
        _check_locks(locks, before, result)
    inserted = _register(packet, payload["clips"] + payload["items"], reply)
    plan = None
    if payload["clips"]:
        clips, plan = packet.primary_rows(result, inserted=inserted)
    with doc.edit(tr("制作副本" if duplicate else "粘贴片段")):
        if plan is not None:
            from .timeline_markers import bind_recordings
            bind_recordings(doc.data, clips)
            packet.apply_timing(doc, result, plan)
            doc.data["clips"] = clips
        else:
            _append_timed(doc, packet, result, inserted)
        doc.choose(*reply["ids"])
        if len(doc.selected()) != len(inserted):
            raise ValueError(tr(_STALE))
        show_tracks(doc.data, doc.selected())
        doc.position = reply["startTime"]
    return reply["startTime"]


def place_in_editor(editor, payload, at=None, *, duplicate=False):
    timeline, doc = editor.timeline, editor.doc
    tolerance = 7 / timeline.pps if timeline.snapping else 0.
    if at is None and not duplicate and timeline.underMouse():
        # Query only in our timeline at the instant of an explicit command.
        from PySide6.QtGui import QCursor
        point = timeline.mapFromGlobal(QCursor.pos())
        if timeline.left <= point.x() <= timeline.left + timeline.span and timeline.rect().contains(point):
            at = timeline.at(point.x())
    start = doc.paste(payload, at, duplicate=duplicate, tolerance=tolerance)
    if start is None:
        return
    reveal_tracks(timeline, doc.selected())
    editor.monitor.seek(start)
    editor.changed_selection()
    timeline.ensure_visible()


def reveal_tracks(timeline, items):
    """The shelf and clipboard both send EditorStore.trackReveal before reflow."""
    keys = {track(row) for row in items}
    if keys & {"text", "sticker", "motion"}:
        timeline.folded.discard("layers")
        timeline._all_layers = True
    if keys & {"music", "sound", "voiceover"}:
        timeline.folded.discard("audio")
    if keys & {"zoom", "tilt", "camera", "screen_effects", "blur"}:
        timeline.folded.discard("lens")
    if keys & {"screen_effects", "blur"}:
        timeline.folded.discard("effects")
    timeline.save_track_preferences()

