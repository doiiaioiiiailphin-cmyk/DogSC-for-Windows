"""AudioClip, VideoAudioAttachment and VisualClipSound coding."""
from __future__ import annotations

from .common import number, relative, uuid_for


def _origin(fields, default):
    return dict(group=uuid_for(fields.get("group") or default),
                isRecordingSound=bool(fields.get("isRecordingSound")),
                normalizesAsVoice=bool(fields.get("normalizesAsVoice")),
                microphone=bool(fields.get("microphone")),
                videoTimeAtAudioZero=number(fields.get("videoTimeAtAudioZero")),
                videoSecondsPerAudioSecond=number(fields.get("videoSecondsPerAudioSecond"), 1., .0001, 10000),
                videoRateAtDetach=number(fields.get("videoRateAtDetach"), 1., .01, 100))


def audio_clip(key, path, start, duration, source, speed, gain, *, muted=False,
               fade_in=0., fade_out=0., kind="music", lane=0, duck=False, origin=None):
    result = dict(id=uuid_for(key), sourcePath=relative(path),
                  timing=dict(startTime=max(0., start), duration=duration),
                  sourceStart=max(0., source), playbackRate=speed, volume=number(gain, 1, 0, 3),
                  isMuted=bool(muted), fadeIn=number(fade_in, 0, 0, duration),
                  fadeOut=number(fade_out, 0, 0, duration), kind=kind if kind in ("music", "effect", "voiceover") else "music",
                  lane=max(0, int(number(lane))), ducksUnderSpeech=bool(duck))
    if origin:
        result["videoOrigin"] = _origin(origin, result["id"])
    return result


def write_sound(item):
    sound = item.get("soundtrack")
    if not isinstance(sound, dict) or not sound.get("path") or "audio_parts" in item:
        return None
    gain = (
        number(sound.get("volume"), 1., 0., 3.) * number(item.get("volume"), 1., 0., 3.))
    return dict(path=relative(sound["path"]), volume=min(3., gain),
                isMuted=bool(item.get("muted") or sound.get("muted")),
                fadeIn=number(sound.get("fade_in"), 0., 0.), fadeOut=number(sound.get("fade_out"), 0., 0.))


def read_sound(pkg, spec):
    if not spec or not (path := pkg.asset(spec.get("path"))):
        return None
    return dict(path=path, volume=number(spec.get("volume"), 1., 0., 3.), muted=bool(spec.get("isMuted")),
                fade_in=number(spec.get("fadeIn"), 0., 0.), fade_out=number(spec.get("fadeOut"), 0., 0.))


def write_attachment(item):
    if "audio_parts" not in item:
        return None
    if item.get("audio_group"):
        return {"detached": {"_0": uuid_for(item["audio_group"])}}
    parts = []
    for index, part in enumerate(item.get("audio_parts") or ()):
        if not part.get("path") or part.get("hidden") or not part.get("enabled", True):
            continue
        duration = number(part.get("duration"), 0., 0.)
        if duration <= 0:
            continue
        origin = part.get("video_origin")
        if not origin and part.get("microphone"):
            origin = dict(microphone=True, isRecordingSound=True, normalizesAsVoice=True)
        parts.append(audio_clip(part.get("id") or f"part:{item['id']}:{index}", part["path"],
                                number(part.get("start")), duration, number(part.get("in")),
                                number(part.get("speed"), 1., .01, 100.), part.get("volume", 1.),
                                muted=part.get("muted", False), fade_in=part.get("fade_in"),
                                fade_out=part.get("fade_out"), kind=part.get("audio_kind") or part.get("kind", "effect"),
                                duck=part.get("duck"), origin=origin))
    return {"linked": {"_0": parts}}


def read_attachment(pkg, encoded):
    if not isinstance(encoded, dict) or not encoded:
        return {}
    if "detached" in encoded:
        group = encoded["detached"]["_0"]
        return dict(audio_parts=[], audio_group=uuid_for(group))
    if "linked" not in encoded:
        pkg.warn("发现不支持的分离音频类型。")
        return {}
    parts = []
    for index, part in enumerate(encoded["linked"]["_0"]):
        timing = part.get("timing") or {}
        duration = number(timing.get("duration"), 0., 0.)
        path = pkg.asset(part.get("sourcePath"))
        if not path or duration <= 0:
            continue
        key = uuid_for(part.get("id") or f"attached-{index}")
        metadata = dict(id=key, type="audio", start=number(timing.get("startTime")), duration=duration,
                        path=path, speed=number(part.get("playbackRate"), 1., .01, 100),
                        volume=number(part.get("volume"), 1., 0., 3.),
                        muted=bool(part.get("isMuted")), fade_in=number(part.get("fadeIn"), 0., 0.),
                        fade_out=number(part.get("fadeOut"), 0., 0.), audio_kind=part.get("kind", "effect"),
                        duck=bool(part.get("ducksUnderSpeech")))
        metadata["in"] = number(part.get("sourceStart"), 0., 0.)
        if part.get("videoOrigin"):
            origin = _origin(part["videoOrigin"], key)
            metadata.update(video_origin=origin, microphone=origin["microphone"])
        try:
            metadata["source_duration"] = pkg.info(path)["duration"]
        except (ValueError, OSError, RuntimeError):
            pass
        parts.append(metadata)
    return dict(audio_parts=parts)


def read_origin(item):
    if item.get("videoOrigin"):
        return _origin(item["videoOrigin"], item.get("id"))
    return None
