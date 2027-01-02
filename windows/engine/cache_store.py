"""Private per-project video block store.

Only runtime options passed by the host can name a cache root. Project assets
stay read-only. Eviction enumerates recognized cache files one at a time;
neither a user-supplied media folder nor an arbitrary directory is removed.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import threading
import time
from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from tempfile import mkstemp

from .errors import EngineError, check_cancel
from .camera import relevant as camera_in_range
from .movement import windows as motion_windows
from .output import tick_count
from .style import resolved_style
from .stickers import joined_indices

_SCHEMA = "DogSC-frames-v8"
_NAMESPACE = "dogsc-frames-v1"
_OWNER = re.compile(r"[0-9a-f]{32}")
_ENTRY = re.compile(r"(\d+)-(\d+)-[0-9a-f]{64}\.mp4")
_LOCK = threading.RLock()
_ACTIVE: dict[Path, int] = {}
_KINDS = ("preview", "export")
_AUDIO = {"system_volume", "mic_volume", "camera_volume", "volume", "system_muted",
          "audio_parts", "audio_group", "soundtrack", "video_origin", "audio_kind", "key_ticks",
          "mic_muted", "muted", "match_loudness", "click_sounds", "typing_sounds",
          "motion_sounds", "click_sound", "typing_sound", "motion_sound", "click_volume",
          "typing_volume", "motion_volume", "fade_in_audio", "fade_out_audio"}
_GIB = 1024**3
_VERIFIED = OrderedDict()


@contextmanager
def lease(path):
    with _LOCK:
        _ACTIVE[path] = _ACTIVE.get(path, 0) + 1
    try:
        yield
    finally:
        with _LOCK:
            _ACTIVE[path] -= 1
            if not _ACTIVE[path]:
                _ACTIVE.pop(path)


def _safe(path: Path) -> bool:
    """Reject directory junctions, symlinks and other reparse points."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return True
    return not (stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0)
                & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _regular(info) -> bool:
    return stat.S_ISREG(info.st_mode) and not (
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _block_sizes(folder):
    """One directory scan supplies file size and timestamp on Windows."""
    files = {}
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                if not entry.name.endswith((".mp4", ".sha256", ".ranges.json")):
                    continue
                try:
                    info = entry.stat(follow_symlinks=False)
                except FileNotFoundError:
                    continue
                if _regular(info):
                    files[entry.name] = info
    except FileNotFoundError:
        return
    for name, media in files.items():
        match = _ENTRY.fullmatch(name)
        if match:
            side = files.get(name[:-4] + ".sha256")
            size = media.st_size + (side.st_size if side else 0)
            if folder.name=="preview" and (ranges:=files.get(name[:-4]+".ranges.json")):
                size+=ranges.st_size
            yield (side or media).st_mtime, folder / name, size, match


def _file_id(path: Path) -> tuple:
    st = path.stat()
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def _digest(path: Path, *, media=False, cancel=None):
    check_cancel(cancel)
    with path.open("rb") as file:
        size = os.fstat(file.fileno()).st_size
        if not media or size <= 1024 * 1024:
            if cancel is not None:
                signature = hashlib.sha256()
                while chunk := file.read(1024 * 1024):
                    check_cancel(cancel)
                    signature.update(chunk)
                return signature.hexdigest()
            return hashlib.file_digest(file, "sha256").hexdigest()
        # Sampling a large movie avoids scanning gigabytes on each preview.
        # File identity, size and nanosecond timestamps are also part of the
        # signature. Each new preparation or export refreshes the data sample.
        checksum = hashlib.sha256()
        for i in range(5):
            file.seek((size - 65536) * i // 4)
            checksum.update(file.read(65536))
        return checksum.hexdigest()


@dataclass(frozen=True)
class Block:
    first: int
    count: int
    begin: float
    end: float


@dataclass(frozen=True)
class Profile:
    kind: str
    width: int
    height: int
    fps: Fraction
    codec: str
    quality: str
    hardware: bool
    start: float
    end: float

    @property
    def step(self):
        seconds = .5 if self.kind == "preview" else 2.
        return max(1, round(seconds * float(self.fps)))

    @property
    def total(self):
        return tick_count(self.end - self.start, float(self.fps))

    def block(self, first, count=None):
        count = min(self.step if count is None else count, self.total - first)
        return Block(first, count, self.start + float(first / self.fps),
                     min(self.end, self.start + float((first + count) / self.fps)))

    def blocks(self, ranges=None):
        selected = normalize_ranges(ranges)
        for i in range(0, self.total, self.step):
            block = self.block(i)
            if matches(block.begin, block.end, selected):
                yield block


def playback_sync(item):
    """Omit zero clock-relative corrections from cache identities only."""
    sync = item.get("sync") or {}
    ref = sync.get("camera") or {}
    if ref.get("syncAnchorsRelativeToClock") and not any(
            a["offset"] for a in ref.get("syncAnchors") or ()):
        camera = {k:v for k,v in ref.items() if k not in ("syncAnchors", "syncAnchorsRelativeToClock")}
        return sync | {"camera": camera}
    return sync


def normalize_ranges(ranges):
    if ranges is None:
        return None
    if isinstance(ranges, (list, tuple)) and len(ranges) == 2 and isinstance(ranges[0], (float, int)):
        ranges = [ranges]
    return [(float(a), float(b)) for a, b in ranges if b > a]


def matches(begin, end, ranges):
    return ranges is None or any(begin < b and end > a for a, b in ranges)


def _stable_key(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":"), allow_nan=False,
                                     default=str).encode("utf-8")).hexdigest()


class Cache:
    def __init__(self, project):
        settings = project.get("_cache") or {}
        raw = settings.get("root")
        self.base = Path(raw) / _NAMESPACE if raw and Path(raw).is_absolute() else None
        self.enabled = self.base is not None and bool(settings.get("enabled", True))
        ident = settings.get("project_id") or project.get("id") or [
            c.get("path") for c in project.get("clips", ())[:1]
        ]
        self.owner = _stable_key(ident)[:32]
        self.limit = int(max(0., min(float(settings.get("limit_gb", 32)), 65536.)) * _GIB)
        self.enabled = bool(self.enabled and self.limit)
        self._ids = {}
        self._seen = None
        self._next_trim = 0
        self._room = 0

    def folder(self, kind):
        if self.base is None or kind not in _KINDS:
            raise EngineError("请先配置本机预渲染缓存目录。")
        return self.base / self.owner / kind

    def setup(self, kind):
        if not self.enabled:
            raise EngineError("当前未开启缓存。")
        folder = self.folder(kind)
        for part in (self.base.parent, self.base, folder.parent, folder):
            if not _safe(part):
                raise EngineError("缓存目录含有重解析点，请使用普通本地目录。")
            part.mkdir(parents=True, exist_ok=True)
        return folder

    def snapshot_assets(self):
        """A preview block holds its decoded bytes and one set of file identities."""
        self._seen = set()

    def _asset(self, path):
        if not path:
            return None
        filename = Path(path)
        try:
            if self._seen is None or filename not in self._seen:
                stamp = _file_id(filename)
                if filename not in self._ids or stamp != self._ids[filename][0]:
                    self._ids[filename] = (stamp, _digest(filename, media=True))
                if self._seen is not None:
                    self._seen.add(filename)
            return str(filename), self._ids[filename]
        except OSError as exc:
            raise EngineError(f"无法核对缓存依赖的素材：{filename}") from exc

    def path(self, project, profile, block):
        """Hash only visible inputs in this slice, never the whole project."""
        clips, effects = [], []
        begin, end = block.begin, block.end
        timeline = project.get("clips", ())
        for index, item in enumerate(timeline):
            if item["start"] >= end or item["start"] + item["duration"] <= begin:
                continue
            style = {k: v for k, v in resolved_style(project, item).items() if k not in _AUDIO}
            if style["background"] in ("image", "video"):
                style["image"] = self._asset(style["image"])
            else:
                style.pop("image", None)
            offsets = item.get("offsets") or {}
            if index and item["start"] + .36 > begin:
                prior = timeline[index-1]
                previous = resolved_style(project, prior)
                # Padding, frame proportions and the outgoing camera settle
                # into this segment after the cut, independently of cut audio.
                clips.append(dict(transition={k:v for k,v in previous.items() if k not in _AUDIO},
                                  crop=prior.get("crop"), visible=not prior.get("hidden"),
                                  enabled=prior.get("enabled", True), speed=prior.get("speed", 1),
                                  media=self._asset(prior.get("path")) if previous["frame"] != "none"
                                  else bool(prior.get("path")), camera=bool(prior.get("camera")),
                                  camera_only=bool(prior.get("camera_only"))))
            sync = playback_sync(item)
            clips.append({
                "scene": style, "source": self._asset(item.get("path")),
                **({"media_rotation":item["media_rotation"]} if item.get("media_rotation") else {}),
                "crop": item.get("crop"), "in": item.get("in", 0), "speed": item.get("speed", 1),
                "start": item["start"], "duration": item["duration"],
                "offsets": {k: offsets.get(k, 0) for k in ("pointer", "camera", "path")},
                "sync": {k: sync.get(k) for k in ("pointer", "camera", "path")},
                "pointer": self._asset(item.get("pointer")),
                "camera": self._asset(item.get("camera")) if style["camera_visible"] else None,
                "camera_only": bool(item.get("camera_only")),
                "hidden": item.get("hidden", False), "enabled": item.get("enabled", True),
            })
        if not clips:
            scene = {k: v for k, v in resolved_style(project).items() if k not in _AUDIO}
            if scene["background"] in ("image", "video"):
                scene["image"] = self._asset(scene["image"])
            clips.append(scene)
        all_fx = project.get("effects", ())
        key_groups = {e["group_id"] for e in all_fx if e.get("type") == "key" and e.get("group_id")
                      and e["start"] < end and e["start"] + e["duration"] > begin}
        shutter = .5 / max(1., float(project.get("fps", 30)))
        # A held 3D card can determine this block well beyond its own span.
        # A camera aperture also looks one project frame past a host boundary.
        tilts = [e for e in all_fx if e.get("type") == "tilt" and e["start"] < begin - shutter
                 and e.get("enabled", True) and not e.get("hidden")]
        preceding_tilt = max(tilts, key=lambda e: e["start"], default=None)
        slots = False
        joined = joined_indices(all_fx, begin, end)
        for index, fx in enumerate(all_fx):
            if fx.get("type") == "audio" or fx.get("hidden") or not fx.get("enabled", True):
                continue
            spatial = fx.get("type") in ("zoom", "tilt")
            guard = shutter if spatial else 0.
            if (fx.get("cameraSlot") or fx.get("camera_mode") in ("inset", "behind", "hidden", "automatic")):
                guard = .36 + 2*shutter
                slots = True
            a, b = fx["start"], fx["start"] + fx["duration"]
            relevant = index in joined or (a < end + guard and b > begin - guard)
            if not relevant and fx.get("type") == "key" and fx.get("group_id") in key_groups:
                relevant = True
            if not relevant and fx is preceding_tilt and motion_windows(fx)[2] <= .0001:
                relevant = True
            # A touching zoom inherits the exact preceding viewport, including
            # when the handoff starts just before the current cache boundary.
            if not relevant and fx.get("type") == "zoom" and fx.get("exit_transition") == 0:
                relevant = any(n.get("type") == "zoom" and abs(n["start"] - b) < .001 and
                               n["start"] < end + guard and n["start"] + n["duration"] > begin - guard
                               for n in all_fx)
            if not relevant:
                continue
            values = {k: v for k, v in fx.items() if k not in _AUDIO and k != "id"}
            if fx.get("type") == "motion":
                # Rendered footage already reflects these authoring inputs.
                # Omit multi-megabyte embedded source images from the frame hash.
                for name in ("elementEdits", "properties", "html_path", "source_html"):
                    values.pop(name, None)
            if values.get("path"):
                values["path"] = self._asset(values["path"])
            effects.append(values)
        profile_key = (profile.kind, profile.width, profile.height, str(profile.fps), profile.codec,
                       profile.quality, profile.hardware, project.get("fps", 30))
        if profile.kind=="preview" and (project.get("_cache") or {}).get("timeline_preview"):
            profile_key+=("monitor-60",)
        if any(clip.get("pointer") for clip in clips):
            profile_key+=("cursor-resources-v2",)
        if any(clip.get("scene",clip.get("transition",clip)).get("frame","none").startswith(("mac","window","browser"))
               for clip in clips):
            profile_key+=("windows-desktop-frame-v4",)
        motion = camera_in_range(project.get("camera_motion") or (), begin, end)
        looks = [e for e in project.get("screen_effects") or () if e["start"] < end
                 and e["start"] + e["duration"] > begin and not e.get("hidden") and e.get("enabled", True)]
        if looks:
            # A region ending at project duration does not feather its last edge.
            effects.append({"looks": looks, "end": project.get("duration")})
        if slots:
            effects.append({"camera_slot_end": project.get("duration")})
        key = _stable_key((_SCHEMA, profile_key, block.begin, block.count, clips, effects, motion))
        return self.folder(profile.kind) / f"{round(begin*1e6)}-{round(end*1e6)}-{key}.mp4"

    def valid(self, path, *, touch=False, cancel=None):
        """Verify once per physical incarnation, even across a previously failed run."""
        try:
            checksum = path.with_suffix(".sha256")
            media = path.lstat()
            side = checksum.lstat()
            if not (_regular(media) and _regular(side)):
                return False
            stamp = (media.st_dev, media.st_ino, media.st_size, media.st_mtime_ns, media.st_ctime_ns)
            token = checksum.read_bytes() if side.st_size == 64 else None
            key = (stamp, token)
            with _LOCK:
                known = _VERIFIED.get(path) == key
            if not known:
                if token is None or token != _digest(path, cancel=cancel).encode("ascii"):
                    return False
                with _LOCK:
                    _VERIFIED[path] = key
                    if len(_VERIFIED) > 4096:
                        _VERIFIED.popitem(last=False)
            if touch and time.time() - side.st_mtime > 30:
                checksum.touch(exist_ok=True)
            return True
        except OSError:
            return False

    def _entries(self):
        if self.base is None or not self.base.is_dir() or not _safe(self.base) or not _safe(self.base.parent):
            return
        for owner in self.base.iterdir():
            if not _OWNER.fullmatch(owner.name) or not owner.is_dir() or not _safe(owner):
                continue
            for kind in _KINDS:
                folder = owner / kind
                if not folder.is_dir() or not _safe(folder):
                    continue
                for stamp, path, size, match in _block_sizes(folder):
                    yield (stamp, path, size, owner.name == self.owner, kind,
                           int(match[1]) / 1e6, int(match[2]) / 1e6)

    def _unlink(self, path):
        if _ACTIVE.get(path, 0):
            return False
        try:
            if not _safe(path) or not _ENTRY.fullmatch(path.name):
                return False
            path.unlink(missing_ok=True)
            checksum = path.with_suffix(".sha256")
            if _safe(checksum):
                checksum.unlink(missing_ok=True)
            if path.parent.name=="preview":
                ranges=path.with_suffix(".ranges.json")
                if _safe(ranges):
                    ranges.unlink(missing_ok=True)
            return True
        except OSError:
            # An active player may own a read handle on Windows.
            return False

    def commit(self, temporary, target, *, cancel=None):
        """Install a verified complete block without touching current scratch files."""
        size = temporary.stat().st_size + 64
        if size > self.limit:
            return False
        digest = _digest(temporary, cancel=cancel).encode("ascii")
        check_cancel(cancel)
        with _LOCK:
            if self.valid(target, cancel=cancel):
                return True
            if _ACTIVE.get(target):
                return False
            if size > self._room or time.monotonic() >= self._next_trim:
                entries = sorted(self._entries())
                used = sum(row[2] for row in entries)
                free = shutil.disk_usage(target.parent).free
                self._room = min(self.limit - used, free - 96 * 1024**2)
                for _, path, nbytes, *_ in entries:
                    if self._room >= size:
                        break
                    if self._unlink(path):
                        self._room += nbytes
                self._next_trim = time.monotonic() + 5
            if size > self._room:
                return False
            if not _safe(target) or not _safe(target.with_suffix(".sha256")):
                return False
            fd, name = mkstemp(dir=target.parent, prefix=".dogsc-", suffix=".checksum")
            try:
                with os.fdopen(fd, "wb") as file:
                    file.write(digest)
                os.replace(temporary, target)
                os.replace(name, target.with_suffix(".sha256"))
                _VERIFIED[target] = (_file_id(target), digest)
                if len(_VERIFIED) > 4096:
                    _VERIFIED.popitem(last=False)
            finally:
                Path(name).unlink(missing_ok=True)
            self._room -= size
            return True

    def clear(self, scope, ranges, *, cancelled=None):
        if scope not in ("all", "others", "project", *_KINDS):
            raise EngineError(f"未知的缓存清理范围：{scope}")
        ranges = normalize_ranges(ranges)
        freed = 0
        with _LOCK:
            if cancelled and cancelled():
                return 0
            for _, path, size, own, kind, begin, end in list(self._entries()):
                if scope == "others" and own:
                    continue
                if scope in ("project", *_KINDS) and not own:
                    continue
                if scope in _KINDS and kind != scope:
                    continue
                if cancelled and cancelled():
                    break
                if matches(begin, end, ranges) and self._unlink(path):
                    freed += size
        return freed


def _settings_context(project):
    # Explicit management calls also accept the settings dict (preferences
    # dialog with no project open). Renderers only read the trusted _cache key.
    project = project or {}
    return Cache({"_cache": project} if "root" in project and "_cache" not in project else project)


def cache_usage(project):
    cache = _settings_context(project)
    result = dict(total=0, project=0, others=0, preview=0, export=0, limit=cache.limit)
    with _LOCK:
        for _, _, size, own, kind, *_ in cache._entries():
            result["total"] += size
            result["project" if own else "others"] += size
            if own:
                result[kind] += size
    return result


def clear_cache(project, scope="others", ranges=None, *, cancelled=None):
    if scope=="preview" and ranges is not None and (project.get("_cache") or {}).get("timeline_preview"):
        from .cache import _preview_profile
        from .timeline_preview import clear
        return clear(_settings_context(project),_preview_profile(project,None,None,None),
                     project,ranges,cancelled)
    return _settings_context(project).clear(scope, ranges, cancelled=cancelled)

