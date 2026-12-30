"""Recording library. An unused source keeps its clocks, crop and source markers."""
from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path

from .common import FULL, PRIMARY, crop, native_crop, number, relative, uuid_for


# CaptureConfiguration.swift CaptureSource raw values are part of the v28
# wire format. A Windows capture card occupies the device source role.
CAPTURE_SOURCES={"display":"整块屏幕","window":"单个窗口","region":"自选区域",
                 "device":"iOS 设备","camera":"仅摄像头"}
CAPTURE_KINDS={value:key for key,value in CAPTURE_SOURCES.items()}


def read_marker(marker, ident, index):
    serial = max(1, int(number(marker.get("number"), index + 1)))
    name = str(marker.get("name") or "").strip()
    item = dict(id=ident, type="marker", number=serial, start=number(marker["sourceTime"]),
                duration=number(marker.get("duration"), 0., 0.), text=name or f"标记 {serial}")
    if not name:
        item["implicit_name"] = True
    return item


def write_marker(item, ident, source_time):
    marker = dict(id=uuid_for(ident), sourceTime=number(source_time, 0., 0.))
    if item.get("number") is not None:
        marker["number"] = max(1, int(number(item["number"], 1)))
    name = str(item.get("text") or "").strip()
    if name and not item.get("implicit_name"):
        marker["name"] = name
    # RecordingMarker.duration is on the output clock, including the part
    # temporarily outside the project's right edge (RecorderCore v0.4.3).
    length = number(item.get("range_duration", item.get("duration")))
    if length > 0:
        marker["duration"] = length
    return marker


def read_library(pkg, sources, markers, title):
    """Preserve sources that have no occurrence on the edited timeline."""
    grouped = {}
    for i, marker in enumerate(markers):
        if marker.get("insertedSourceID") or number(marker.get("sourceTime"), -1) < 0:
            continue
        key = uuid_for(marker.get("sourceID") or PRIMARY)
        ident = uuid_for(marker.get("id") or f"marker-{i}")
        grouped.setdefault(key, {}).setdefault(ident, read_marker(marker, ident, i))
    result = []
    for index, (ident, (media, native)) in enumerate(sources.items()):
        if not media.get("path"):
            continue
        path = Path(media["path"])
        try:
            info = pkg.info(str(path))
        except (ValueError, OSError, RuntimeError):
            pkg.warn(f"未使用的录制源无法读取 {path.name}")
            continue
        name = (title if ident == PRIMARY else native.get("name")) or path.stem
        entry = dict(id=ident, name=str(name), source_duration=info["duration"],
                     crop=crop(native.get("crop")), reference=False,
                     color_index=int(number(native.get("colorIndex"), index, 0)),
                     has_audio=bool(info.get("has_audio") or media.get("system_audio")),
                     markers=sorted(grouped.get(ident, {}).values(), key=lambda item: item["start"]),
                     **deepcopy(media))
        if native.get("cameraContentCrop"):
            entry["camera_crop"] = crop(native["cameraContentCrop"])
        result.append(entry)
    return result


class RecordingPool:
    """Allocate native IDs once, regardless of timeline ordering or trim."""

    def __init__(self, graph, doc, fps, manifest):
        self.graph = graph
        self.additional = []
        self.fps = fps
        self.manifest = manifest
        self.records = {}
        self.alias = {}
        self.crops = {}
        self.identities = {}
        self.by_path = {}
        for i, item in enumerate(doc.get("recordings") or ()):
            path = relative(item.get("path"))
            if not path:
                continue
            ident = uuid_for(item.get("id") or f"library:{path}:{i}")
            if ident in self.records:
                raise ValueError("工程中存在重复的原始录制标识。")
            self.records[ident] = item
            self.by_path.setdefault(path, []).append(ident)
        if PRIMARY in self.records:
            self._register(self.records[PRIMARY], PRIMARY)

    def _identity(self, item):
        # Compare the four roles known to ProjectMediaManifest. A Windows-only
        # split system track also participates in deduplication.
        return json.dumps(self.manifest(item, system=True), sort_keys=True, ensure_ascii=False)

    def _register(self, item, requested=None, style=None):
        path = relative(item.get("path"))
        manifest = self.manifest(item, system=bool(requested))
        identity = self._identity(item)
        frame_rate = number(item.get("capture_fps"), self.fps)
        source="camera" if item.get("camera_only") else item.get("source_kind")
        capture = dict(source=CAPTURE_SOURCES.get(source,CAPTURE_SOURCES["display"]),
                       captureFrameRate=int(frame_rate) if frame_rate in (30, 60, 90, 120) else self.fps,
                       recordsSystemAudio=bool(item.get("system_audio") or item.get("has_audio")),
                       recordsCamera=bool(item.get("camera")), recordsMicrophone=bool(item.get("microphone")))
        source_crop = crop(item.get("crop" if requested else "source_crop"))
        if not self.crops:
            key = PRIMARY
            self.graph.update(media=manifest, capture=capture)
            if tuple(source_crop) != FULL:
                self.graph["canvas"]["crop"] = native_crop(source_crop)
        else:
            key = requested or uuid_for("recording:" + identity)
            if key in self.crops or (not requested and key in self.records):
                key = uuid_for(f"recording:{identity}:{len(self.crops)}")
            extra = dict(id=key, media=manifest, name=str(item.get("name") or Path(path).stem),
                         capture=capture, crop=native_crop(source_crop))
            if item.get("color_index") is not None:
                extra["colorIndex"] = int(number(item.get("color_index"), 0, 0))
            camera_crop = item.get("camera_crop") or (style or {}).get("camera_crop")
            if camera_crop:
                extra["cameraContentCrop"] = native_crop(camera_crop)
            self.additional.append(extra)
        if requested:
            self.alias[requested] = key
        self.identities.setdefault(identity, key)
        self.crops[key] = source_crop
        return key

    def for_clip(self, clip, style):
        path = relative(clip["path"])
        preferred = clip.get("source_id") or clip.get("recording_id")
        ident = uuid_for(preferred) if preferred else ""
        candidates = self.by_path.get(path) or ()
        if ident not in candidates:
            identity = self._identity(clip)
            ident = next((key for key in candidates if self._identity(self.records[key]) == identity), "")
            if not ident and len(candidates) == 1:
                ident = candidates[0]
        if ident:
            source = self.records[ident]
            # Picking just the original path also recovers its independent tracks.
            # Keep explicit, clip-specific media clocks as a distinct source.
            if self._identity(source | clip) == self._identity(source):
                return self.alias.get(ident) or self._register(source, ident, style)
        identity = self._identity(clip)
        return self.identities.get(identity) or self._register(clip, style=style)

    def finish(self):
        for ident, source in self.records.items():
            if ident not in self.alias:
                self._register(source, ident)

    def markers(self, existing):
        """Merge timeline occurrences with source-only markers, once per source."""
        output = []
        seen_ids, signatures = set(), set()

        def add(marker):
            signature = (marker.get("sourceID", PRIMARY), marker.get("insertedSourceID"),
                         round(marker["sourceTime"], 8), round(marker.get("duration", 0), 8),
                         marker.get("name", ""))
            # Legacy Windows-only records can have distinct IDs for a visual
            # item and its library entry. Native numbered markers keep their
            # identity even when two marks overlap exactly.
            if marker["id"] in seen_ids or ("number" not in marker and signature in signatures):
                return
            seen_ids.add(marker["id"])
            signatures.add(signature)
            output.append(dict(number=len(output)+1) | marker)

        for marker in existing:
            add(marker)
        for ident, record in self.records.items():
            source_id = self.alias[ident]
            for i, m in enumerate(record.get("markers") or ()):
                marker = write_marker(m, m.get("id") or f"{ident}:marker-{i}", m.get("start"))
                if source_id != PRIMARY:
                    marker["sourceID"] = source_id
                add(marker)
        return output
