"""Read-only recovery for a recording interrupted before project.json was written."""
from __future__ import annotations

import json
from pathlib import Path, PureWindowsPath

import av

from .model import CaptureError, CaptureResult
from .framing import valid_crop


def _local(root: Path, name: str, suffixes: tuple[str, ...]) -> Path:
    rel = PureWindowsPath(name)
    if (rel.is_absolute() or rel.drive or rel.root or ".." in rel.parts or ":" in name
            or rel.suffix.lower() not in suffixes):
        raise CaptureError("录制恢复记录中的路径不安全。")
    path = root.joinpath(*rel.parts).resolve()
    if not path.is_relative_to(root):
        raise CaptureError("录制恢复记录指向了工程目录之外。")
    return path


def _inspect(path: Path, *, audio: bool = False):
    with path.open("rb") as source, av.open(source, format="mov", mode="r") as media:
        streams = media.streams.audio if audio else media.streams.video
        if not streams:
            raise CaptureError(f"找不到可用媒体轨道。{path.name}")
        stream = streams[0]
        first = next(media.decode(stream), None)
        if first is None:
            raise CaptureError(f"文件未包含完整的首帧。{path.name}")
        if audio:
            return None
        fps = float(stream.average_rate or stream.guessed_rate or 30)
        duration = float((stream.duration or 0) * stream.time_base)
        if duration <= 0:
            duration = (media.duration or 0) / 1e6
        if duration <= 0:
            # An interrupted file may contain complete fragments but no trailer.
            duration = 1 / max(fps, 1)
            try:
                for packet in media.demux(stream):
                    if packet.pts is not None:
                        duration = max(duration, float((packet.pts + (packet.duration or 1)) * packet.time_base))
            except (av.FFmpegError, EOFError):
                pass
        return first.width, first.height, duration, fps, stream.codec_context.name


def recover_recording(folder: Path | str) -> CaptureResult:
    """Return playable local tracks. Never alter a manifest or any captured file."""
    root = Path(folder).resolve()
    manifest = _local(root, "recovery/manifest.json", (".json",))
    warnings = []
    try:
        if manifest.stat().st_size > 4 * 1024 * 1024:
            raise CaptureError("录制恢复记录过大。")
        data = json.loads(manifest.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict):
            raise CaptureError("录制恢复记录格式不正确。")
        # Windows manifests enumerate every enabled track before any writer
        # starts. A sibling file alone is never evidence that input was on.
        legacy = "tracks" not in data
        tracks = data.get("tracks", {})
        if not isinstance(tracks, dict):
            warnings.append("恢复轨道记录格式不正确。")
            tracks = {}
        name = data.get("screenFile") or tracks.get("screen")
        if not isinstance(name, str):
            raise CaptureError("恢复记录缺少主视频。")
        main = _local(root, name, (".mp4", ".mov"))
        width, height, duration, fps, codec = _inspect(main)
        rate = data.get("targetFrameRate")
        fps = round(rate if type(rate) in (float,int) and 1 <= rate <= 240 else fps)
    except (ValueError, TypeError, OSError, av.FFmpegError, OverflowError) as e:
        raise CaptureError(f"未能读取可恢复的主视频。{e}") from e
    if data.get("state") != "complete":
        warnings.append("录制未正常结束，已加载仍可读取的内容，末尾可能缺少部分画面。")
    optional = {}
    for role, default in (("pointer", "events/pointer.jsonl"),
                          ("system_audio", "media/system.m4a"),
                          ("microphone", "media/microphone.m4a"),
                          ("camera", "media/camera-0001.mov")):
        if not legacy and role not in tracks:
            continue
        name = default if legacy else tracks[role]
        if not isinstance(name, str) or not name:
            if name is not None:
                warnings.append(f"已略过损坏的 {role} 轨。")
            continue
        try:
            path = _local(root, name, (Path(default).suffix,))
            if path == main or not path.is_file():
                if role in tracks and path != main:
                    warnings.append(f"恢复时找不到 {role} 轨。")
                continue
            if role != "pointer":
                _inspect(path, audio=role != "camera")
            optional[role] = path
        except (ValueError, OSError, av.FFmpegError, CaptureError) as e:
            warnings.append(f"已略过损坏的 {role} 轨。{e}")
    def strength(key):
        value = data.get(key)
        return float(value) if isinstance(value, (float, int)) and 0 <= value <= 1 else 0.

    kind = data.get("sourceKind")
    encoder = data.get("encoder")
    return CaptureResult(screen=main, duration=duration, width=width, height=height,
                         source_kind=kind if kind in ("display","window","region","camera","device") else "",
                         cursor_visible=data["cursorVisible"] if type(data.get("cursorVisible")) is bool else None,
                         fps=fps if 1 <= fps <= 240 else 30, warnings=warnings,
                         camera_mirror=data.get("cameraMirror") is True,
                         camera_beauty=strength("cameraBeauty"),
                         camera_whitening=strength("cameraWhitening"),
                         camera_crop=valid_crop(data.get("cameraCrop")) if "camera" in optional else None,
                         encoder=encoder if isinstance(encoder,str) and encoder else codec, **optional)
