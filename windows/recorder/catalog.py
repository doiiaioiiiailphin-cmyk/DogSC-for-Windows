"""Read-only recent package summaries for the recorder and status menu."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import json
from pathlib import Path
import re
import stat


@dataclass(frozen=True)
class ProjectSummary:
    path: Path
    title: str
    edited: bool

    def caption(self, t):
        state = t("已编辑", "Edited") if self.edited else t("未编辑", "Not Edited")
        return f"{'🎬' if self.edited else '📄'} {self.title} ({state})"


def source_name(capture):
    """RecordingProjectNaming.sourceName, with RecorderCore's encoded enum."""
    source = capture.get("source")
    def first(*keys):
        for key in keys:
            value = capture.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    if source == "单个窗口":
        return first("selectedApplicationName", "windowName") or "窗口"
    if source == "自选区域":
        return "区域"
    if source == "仅摄像头":
        return first("cameraDeviceName") or "摄像头"
    if source == "iOS 设备":
        return first("deviceName") or "iOS 设备"
    return "屏幕"


def automatic_title(capture, created):
    return f"{source_name(capture)} · {created:%Y-%m-%d %H-%M-%S}"


def recording_title(target, application="", created=None):
    """Keep the original source stamp while avoiding private window captions."""
    capture = dict(source={"window":"单个窗口", "region":"自选区域", "camera":"仅摄像头",
                           "device":"iOS 设备"}.get(target.mode,"整块屏幕"))
    if target.mode == "window":
        capture["selectedApplicationName"] = application
    elif target.mode == "camera":
        capture["cameraDeviceName"] = target.name
    elif target.mode == "device":
        capture["deviceName"] = target.name
    title = automatic_title(capture, created or datetime.now())
    base, _, suffix = title.rpartition(" · ")
    base = re.sub(r'[/\\:?%*|"<>\x00-\x1f]', "-", base)
    return f"{base[:68].rstrip()} · {suffix}"


def _display_title(title, base, authored):
    if not authored and base.startswith(("录屏-", "录制-")):
        parts = base.replace("录屏-", "").replace("录制-", "").split("-")
        if len(parts) >= 5:
            return f"录屏 {parts[1]}-{parts[2]} {parts[3]}:{parts[4]}"
    return title or base


def project_summary(manifest):
    # Read the project only. Never resolve media paths or execute project data.
    # A damaged, newer or very large project stays discoverable by its filename.
    base = manifest.parent.stem
    try:
        with manifest.open("rb") as stream:
            payload = stream.read((16 << 20) + 1)
        if len(payload) > (16 << 20):
            raise ValueError
        graph = json.loads(payload)
        if not 23 <= graph["version"] <= 28 or not isinstance(graph["timeline"], dict):
            raise ValueError
        timeline = graph["timeline"]
        title = graph.get("title", "未命名录制").strip()
        auto = ""
        if graph.get("createdAt"):
            stamp = datetime.fromisoformat(graph["createdAt"].replace("Z","+00:00")).astimezone()
            auto = automatic_title(graph.get("capture") or {}, stamp)
        authored = bool(title and title not in ("未命名录制", auto)
                        and not title.startswith(("录屏-", "录制-")))
        edited = (authored or (timeline.get("sourceSequence") or {}).get("kind", "fullRecording") != "fullRecording"
                  or any(timeline.get(key) for key in ("zoomClips", "screenMotionClips", "cameraMotionClips")))
        return ProjectSummary(manifest, _display_title(title, base, authored), edited)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError):
        return ProjectSummary(manifest, _display_title("", base, False), False)


def _local(path):
    # A status refresh must not contact a network share on its own.
    return path.is_absolute() and not str(path).startswith(("\\\\", "//"))


def recent_packages(remembered, folders, limit=8):
    """Return remembered projects first, then discover immediate local packages."""
    seen = set()
    result = []

    def append(manifest):
        if manifest in seen or not _local(manifest):
            return
        seen.add(manifest)
        try:
            if not manifest.is_symlink() and manifest.is_file():
                result.append(project_summary(manifest))
        except OSError:
            pass

    for path in remembered:
        if path.name.lower() == "project.json":
            append(path)
        elif path.suffix.lower() == ".dogscproject":
            append(path/"project.json")
        if len(result) >= limit:
            return result
    found = []
    for folder in dict.fromkeys(folders):
        if not _local(folder):
            continue
        try:
            for package in folder.iterdir():
                if package.suffix.lower() != ".dogscproject" or package.name.startswith("."):
                    continue
                try:
                    meta = package.lstat()
                except OSError:
                    continue
                if not stat.S_ISDIR(meta.st_mode) or getattr(meta, "st_file_attributes", 0) & (
                        stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_REPARSE_POINT):
                    continue
                found.append((meta.st_mtime_ns, package / "project.json"))
        except OSError:
            continue
    for _, manifest in sorted(found, reverse=True):
        append(manifest)
        if len(result) >= limit:
            break
    return result
