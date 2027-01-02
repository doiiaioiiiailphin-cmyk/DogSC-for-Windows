"""Attached, detached and reattached media clocks for screen and video lanes."""
from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import av

from .errors import EngineError
from .media import MediaPool, open_local
from .style import resolved_style
from .sync import intervals


def _id():
    return str(uuid4()).upper()


def _item(part, start, duration, first, speed, volume, fade_in, fade_out, mic=False):
    return {"type": "audio", "id": part.get("id"), "path": part["path"], "start": start,
            "duration": duration, "in": first, "speed": speed, "volume": volume,
            "muted": bool(part.get("muted")), "fade_in": max(0., fade_in), "fade_out": max(0., fade_out),
            "audio_kind": part.get("audio_kind") or part.get("kind") or "effect", "loop": bool(part.get("loop")),
            "duck": bool(part.get("duck")), "microphone": bool(mic)}


def linked_effects(item, style=None):
    """Resolve each attached audio part against the owner's trim and output rate."""
    rate = float(item.get("speed", 1.))
    begin = float(item.get("in", 0.))
    end = begin + item["duration"] * rate
    if rate <= 0 or item.get("hidden") or not item.get("enabled", True):
        return
    for part in item.get("audio_parts") or ():
        a, b = float(part.get("start", 0.)), float(part.get("duration", 0.))
        b += a
        left, right = max(begin, a), min(end, b)
        if right <= left or not part.get("path") or part.get("hidden") or not part.get("enabled", True):
            continue
        mic = bool(part.get("microphone") or (part.get("video_origin") or {}).get("microphone"))
        gain = float(item.get("volume", 1.))
        muted = item.get("muted")
        if style:
            gain *= float(style["volume"]) * float(style["mic_volume" if mic else "system_volume"])
            muted = muted or style["mic_muted" if mic else "system_muted"]
        speed = float(part.get("speed", 1.))
        sound = _item(part, item["start"]+(left-begin)/rate, (right-left)/rate,
                      part.get("in", 0.) + (left-a)*speed, speed*rate,
                      gain * float(part.get("volume", 1.)), (part.get("fade_in", 0.)-(left-a))/rate,
                      (part.get("fade_out", 0.)-(b-right))/rate, mic)
        if part.get("video_origin"):
            sound["video_origin"] = part["video_origin"]
        sound["muted"] |= bool(muted)
        yield sound


def soundtrack(item, style=None):
    track = item.get("soundtrack")
    if not isinstance(track, dict) or not track.get("path"):
        return None
    gain = float(track.get("volume", 1.)) * float(item.get("volume", 1.))
    if style:
        gain *= float(style["volume"]) * float(style["system_volume"])
    sound = _item(track, item["start"], item["duration"], item.get("in", 0.), item.get("speed", 1.),
                  gain, track.get("fade_in", 0.), track.get("fade_out", 0.))
    sound["muted"] |= bool(item.get("muted") or item.get("hidden") or not item.get("enabled", True)
                           or (style and style["system_muted"]))
    return sound


def _native_parts(item, style):
    if "audio_parts" in item:
        yield from linked_effects(item, style)
        return
    attached = soundtrack(item, style)
    if attached:
        yield attached
        return
    gain = float(item.get("volume", 1.))
    if style:
        gain *= float(style["volume"])
        system = item.get("system_audio")
        system_role = "system_audio" if system or "system_audio" in (item.get("offsets") or {}) else "path"
        tracks = [(system_role, system or item.get("path"), style["system_volume"], style["system_muted"]),
                  ("microphone", item.get("microphone"), style["mic_volume"], style["mic_muted"])]
        if item.get("camera") != item.get("path") and style["camera_volume"] > 0:
            tracks.append(("camera", item.get("camera"), style["camera_volume"], False))
    else:
        tracks = [("path", item.get("path"), 1., False)]
    for role, path, level, muted in tracks:
        if not path or Path(path).suffix.lower() in MediaPool.STILL:
            continue
        for a, b, first, speed in intervals(item, role):
            left = a-item["start"]
            right = item["start"]+item["duration"]-b
            sound = _item(item | {"path": path}, a, b-a, first, speed, gain*level,
                          item.get("fade_in_audio", item.get("fade_in", 0.))-left,
                          item.get("fade_out_audio", item.get("fade_out", 0.))-right,
                          role == "microphone")
            sound["muted"] |= bool(muted)
            yield sound


def _duration(path):
    with open_local(path) as container:
        stream = next(iter(container.streams.audio), None)
        if stream is None:
            return None
        if stream.duration and stream.time_base:
            return float(stream.duration * stream.time_base)
        return float((container.duration or 0)/av.time_base)


def split_audio(project: dict, item: dict) -> list[dict]:
    """Return independently editable audio, without modifying the video owner."""
    rate = float(item.get("speed", 1.))
    if rate <= 0 or item.get("type") == "audio":
        return []
    recording = item.get("type") not in ("video", "motion", "image")
    style = resolved_style(project, item) if recording else None
    group = _id()
    durations = {}
    tracks = []
    for audio in _native_parts(item, style):
        path = str(audio["path"])
        if path not in durations:
            durations[path] = _duration(path)
        duration = durations[path]
        if duration is None or (duration > 0 and audio["in"] >= duration and not audio["loop"]):
            continue
        if audio["speed"] <= 0:
            continue
        if not audio["loop"] and duration > 0:
            audio["duration"] = min(audio["duration"], (duration-audio["in"])/audio["speed"])
        if audio["duration"] <= 1e-7:
            continue
        ratio = rate / audio["speed"]
        local = item.get("in", 0.) + (audio["start"]-item["start"])*rate
        origin = dict(group=group, isRecordingSound=recording,
                      normalizesAsVoice=audio["microphone"] or (recording and not item.get("microphone")),
                      microphone=audio["microphone"], videoTimeAtAudioZero=local-audio["in"]*ratio,
                      videoSecondsPerAudioSecond=ratio, videoRateAtDetach=rate)
        audio.update(id=_id(), path=path, source_duration=duration or audio["in"]+audio["duration"]*audio["speed"],
                     lane=len(tracks), video_origin=origin)
        tracks.append(audio)
    return tracks


def join_audio(item: dict, effects: list[dict]) -> list[dict]:
    """Map matching independent clips back to video time, keeping source edits.

    The detached clips may have moved vertically or horizontally. Their position
    on the timeline never changes where the edited source belongs on reattach.
    """
    group = item.get("audio_group")
    if not group:
        return []
    result = []
    for audio in effects:
        origin = audio.get("video_origin") or {}
        if audio.get("type") != "audio" or origin.get("group") != group or not audio.get("path"):
            continue
        rate = float(origin.get("videoRateAtDetach", 1.))
        ratio = float(origin.get("videoSecondsPerAudioSecond", 1.))
        if rate <= 0 or ratio <= 0:
            raise EngineError("分离音轨的源时钟无效。")
        start = origin.get("videoTimeAtAudioZero", 0.) + audio.get("in", 0.)*ratio
        part = audio | dict(start=start, duration=audio["duration"]*rate, speed=audio.get("speed", 1.)/rate,
                            fade_in=audio.get("fade_in", 0.)*rate, fade_out=audio.get("fade_out", 0.)*rate,
                            lane=0, microphone=bool(origin.get("microphone")))
        result.append(part)
    return result
