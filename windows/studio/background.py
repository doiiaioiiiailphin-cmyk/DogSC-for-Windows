"""Idle-time preparation for a full export. All authority comes from the editor.

Frame blocks are the encoder's regular two-second blocks. A separately keyed,
fully mixed movie uses the same integrity checks, lease table and size budget.
"""
from __future__ import annotations

from concurrent.futures import wait
from contextlib import ExitStack, contextmanager
import ctypes
from dataclasses import dataclass, field
from fractions import Fraction
import hashlib
import logging
import math
import os
from pathlib import Path
import shutil
import threading
from time import monotonic
from uuid import uuid4

import av
from PySide6.QtCore import QObject, QTimer
from PySide6.QtWidgets import QApplication

from engine import Renderer, export_video
from engine.canvas_size import output_size
from engine.cache import _block, beauty_sections, export_sections
from engine.cache_store import Cache, Profile, _SCHEMA, _regular, _safe, _stable_key, lease, playback_sync
from engine.errors import EngineError, ExportCancelled, check_cancel
from engine.output import destination
from engine.style import resolved_style
from . import jobs

_LOG = logging.getLogger(__name__)
_IDLE = 4.
_RESERVE = 96*1024**2
_BUFFER = 1024**2
_MOVIE_FORMAT = "dogsc-ready-movie-v1"
_LOCK = threading.Lock()


class _Unavailable(Exception):
    """No safe, fully prepared movie. The foreground export can proceed normally."""


class _Full(Exception):
    pass


class _Partial(Exception):
    """Only sections requiring a continuous camera tracker remain."""


def _on_ac():
    if os.name != "nt":
        return False
    # SYSTEM_POWER_STATUS, first byte ACLineStatus, fourth byte SystemStatusFlag.
    status = (ctypes.c_ubyte * 12)()
    return bool(ctypes.windll.kernel32.GetSystemPowerStatus(status)
                and status[0] == 1 and not status[3] & 1)


def _interactive():
    app = QApplication.instance()
    return app is not None and app.platformName() not in ("minimal","offscreen")


@contextmanager
def _lower_priority():
    """Change only this pooled worker, restoring it before the next foreground job."""
    active = False
    if os.name == "nt":
        kernel = ctypes.WinDLL("kernel32")
        kernel.GetCurrentThread.restype = ctypes.c_void_p
        kernel.SetThreadPriority.argtypes = (ctypes.c_void_p,ctypes.c_int)
        handle = kernel.GetCurrentThread()
        active = kernel.SetThreadPriority(handle,0x00010000)  # THREAD_MODE_BACKGROUND_BEGIN
    try:
        yield
    finally:
        if active:
            kernel.SetThreadPriority(handle,0x00020000)  # THREAD_MODE_BACKGROUND_END


def _options(settings, data, *, probe=True):
    from .dialogs import CODECS, QUALITY, RATES, RESOLUTION
    local = data.get("export_settings")
    def choice(name, default, allowed):
        if isinstance(local,dict):
            value = local.get(name)
            if type(value) is type(default) and value in allowed:
                return value
        selected = settings.value("export/"+name,default,type=type(default))
        return selected if selected in allowed else default
    side = choice("side",0,RESOLUTION)
    codec = choice("codec","h264",CODECS)
    width,height = output_size(data, side, codec, probe=probe)
    return dict(width=width,height=height, fps=choice("fps",60,RATES) or data["fps"],
                codec=codec, quality=choice("quality","high",QUALITY),
                start=0.,end=data["duration"])


def _profile(project, options, *, allow_short=False):
    duration = float(project["duration"])
    codec = str(options["codec"]).lower()
    quality = str(options["quality"]).lower()
    fps = float(options["fps"])
    width,height = int(options["width"]),int(options["height"])
    if (not 0. < duration <= 7*86400 or (duration < 10. and not allow_short) or not 1 <= fps <= 240
            or codec not in {"av1","h264","hevc"} or quality not in {"low","medium","high","max"}
            or width != options["width"] or height != options["height"]
            or not 2 <= width <= 8192 or not 2 <= height <= 8192 or width%2 or height%2
            or options.get("start",0.) != 0. or options.get("end") not in (None,duration)):
        raise _Unavailable()
    rate = Fraction(str(options["fps"])).limit_denominator(100_000)
    return Profile("export",width,height,rate,codec,quality,
                   bool(project.get("hardware_encoding",True)),0.,duration)


def _beauty(project):
    for clip in project.get("clips",()):
        if clip.get("camera") and not clip.get("hidden") and clip.get("enabled",True):
            style = resolved_style(project,clip)
            if style["camera_visible"] and (style.get("camera_beauty",0)>0
                                             or style.get("camera_whitening",0)>0):
                return True
    return False


def _media(project):
    for clip in project.get("clips",()):
        for name in ("path","camera","system_audio","microphone","pointer"):
            if clip.get(name):
                yield clip[name]
        style = resolved_style(project,clip)
        if style["background"] in ("image","video") and style.get("image"):
            yield style["image"]
    for item in project.get("effects",()):
        if item.get("path") and not item.get("hidden") and item.get("enabled",True):
            yield item["path"]


def _movie(project, profile, cancel=None):
    """Include sound, source identities and CFR profile in the complete movie key.

    Never crawl media libraries or follow project-provided cache destinations.
    Only the timeline snapshot and host's local cache are eligible.
    """
    check_cancel(cancel)
    cache = Cache(project)  # fresh file identities, including on final publication
    if not cache.enabled:
        raise _Unavailable()
    folder = cache.folder("export")
    for path in (cache.base.parent,cache.base,folder.parent,folder):
        if not _safe(path):
            raise _Unavailable()
    dependencies = []
    for raw in dict.fromkeys(_media(project)):
        check_cancel(cancel)
        path = Path(raw)
        if not path.is_absolute() or path.drive.startswith("\\"):
            raise _Unavailable()
        if os.name == "nt" and ctypes.windll.kernel32.GetDriveTypeW(path.anchor) == 4:
            raise _Unavailable()  # do not wake a mapped remote drive during idle work
        info = path.lstat()
        if not _regular(info) or getattr(info,"st_file_attributes",0) & (0x1000|0x40000|0x400000):
            raise _Unavailable()  # offline files and cloud placeholders
        dependencies.append(cache._asset(path))
    fields = {key: project.get(key) for key in (
        "clips","effects","style","screen_effects","camera_motion","width","height",
        "duration","fps","muted_tracks","normalize","match_loudness","loudness")}
    fields["clips"] = [item | {"sync": playback_sync(item)} if item.get("sync") else item
                       for item in project.get("clips", ())]
    if (project.get("style") or {}).get("match_loudness"):
        fields["calibration"] = 2
    key = _stable_key((_MOVIE_FORMAT,_SCHEMA,profile,fields,dependencies))
    check_cancel(cancel)
    return folder / f"0-{round(profile.end*1e6)}-{key}.mp4"


def _valid(cache, path, profile, cancel, *, touch=True):
    check_cancel(cancel)
    if not cache.valid(path,touch=touch,cancel=cancel):
        return False
    try:
        with path.open("rb") as source, av.open(source,mode="r",format="mov") as media:
            track = media.streams.video[0]
            return (track.codec_context.codec.id == av.Codec(profile.codec,"r").id
                    and track.frames == profile.total and track.width == profile.width
                    and track.height == profile.height and
                    abs(float(track.duration*track.time_base) - float(profile.total/profile.fps)) < .002)
    except (av.FFmpegError,OSError,IndexError,TypeError,ValueError):
        return False


def coverage_ranges(project, options, cancel=None):
    """Worker-only query of existing export blocks. Never render, create or touch files."""
    check_cancel(cancel)
    if options.get("codec") == "aac":
        return [], False
    try:
        profile = _profile(project, options, allow_short=True)
        movie = _movie(project, profile, cancel)
        cache = Cache(project)
        with lease(movie):
            if _valid(cache, movie, profile, cancel, touch=False):
                return [(profile.start,profile.end)], True
        result = []
        for part, reusable in export_sections(cache, project, profile, cancel):
            check_cancel(cancel)
            if not reusable:
                continue
            path = cache.path(project,profile,part)
            with lease(path):
                if not cache.valid(path,cancel=cancel):
                    continue
            if result and part.begin <= result[-1][1]+1e-8:
                result[-1] = result[-1][0],part.end
            else:
                result.append((part.begin,part.end))
        return result, False
    except ExportCancelled:
        raise
    except (_Unavailable,KeyError,OSError,TypeError,ValueError,OverflowError):
        return [], False


def coverage(project, options, cancel=None):
    """Fraction of the programme covered, including a partial final block."""
    ranges, complete = coverage_ranges(project,options,cancel)
    if not ranges:
        return 0.
    return 1. if complete else min(1.,sum(b-a for a,b in ranges)/float(project["duration"]))


def _restore(project, options, cancel):
    """Opening a project checks existing coverage without starting a writer."""
    cache = Cache(project)
    if not cache.enabled or not cache.folder("export").is_dir():
        return None, 0.
    ranges, complete = coverage_ranges(project, options, cancel)
    if complete:
        return _movie(project, _profile(project, options, allow_short=True), cancel), 1.
    return None, min(1., sum(b-a for a,b in ranges) / project["duration"])


def _room(folder, amount=0):
    if shutil.disk_usage(folder).free < _RESERVE+amount:
        raise _Full()


@dataclass
class _Task:
    stop: threading.Event = field(default_factory=threading.Event)
    checkpoint: threading.Event = field(default_factory=threading.Event)
    phase: str = "rendering"
    fraction: float = 0.
    committed: float = 0.
    frames: tuple[int,int] | None = None
    next_check: float = 0.
    rendering_range: tuple[float,float] | None = None

    def cancel(self):
        if self.stop.is_set():
            return True
        now = monotonic()
        if now >= self.next_check:
            self.next_check = now+.4
            if not _on_ac():
                self.stop.set()
        return self.stop.is_set()


def _prepare(task, project, options):
    """No QObject, editor or live settings cross into this worker."""
    if not _LOCK.acquire(blocking=False):
        raise ExportCancelled()
    try:
        with _lower_priority(), ExitStack() as pins:
            profile = _profile(project,options)
            cache = Cache(project)
            check_cancel(task.cancel)
            movie = _movie(project,profile,task.cancel)
            with lease(movie):
                if _valid(cache,movie,profile,task.cancel):
                    return movie
            folder = cache.setup("export")
            _room(folder)
            total = completed = 0
            with Renderer(project) as renderer:
                for part, reusable in export_sections(cache, project, profile, task.cancel):
                    check_cancel(task.cancel)
                    if not reusable:
                        continue
                    def advance(n):
                        task.frames = (n,profile.total)
                        task.fraction = min(completed+n,profile.total-.01)/profile.total
                        task.rendering_range = (part.begin,min(part.end,part.begin+n/float(profile.fps)))
                        # Small cooperative yield even when a fast GPU is available.
                        if task.stop.wait(.002):
                            raise ExportCancelled()
                        return task.checkpoint.is_set()
                    expected = cache.path(project,profile,part)
                    with _block(cache,renderer,profile,part,advance,task.cancel) as (piece, _):
                        if piece != expected:
                            raise _Full()
                        # Keep our earlier blocks available through remux. On a full
                        # cache we stop rather than cycling through our own blocks.
                        pins.enter_context(lease(piece))
                        total += piece.stat().st_size
                    completed += part.count
                    task.committed = task.fraction = completed/profile.total
                    task.frames = None
                    task.rendering_range = None
                    if task.checkpoint.is_set():
                        raise ExportCancelled()
                    check_cancel(task.cancel)
                    _room(folder)
            if completed < profile.total:
                raise _Partial()
            if movie != _movie(project,profile,task.cancel):
                raise _Unavailable()
            if total*2 > cache.limit:
                raise _Full()
            _room(folder,total+math.ceil(profile.end*24_000))
            task.phase = "mixing"
            staged = folder / (".dogsc-mix-"+uuid4().hex+".mp4")
            # The normal encoder reuses every eligible picture packet and builds
            # the audio track from this exact snapshot. No intermediate WAV.
            export_video(project,staged,cancel=task.cancel,**options)
            try:
                check_cancel(task.cancel)
                if movie != _movie(project,profile,task.cancel):
                    raise _Unavailable()
                if not cache.commit(staged,movie,cancel=task.cancel):
                    raise _Full()
                check_cancel(task.cancel)
                with lease(movie):
                    if not _valid(cache,movie,profile,task.cancel):
                        raise _Unavailable()
                return movie
            finally:
                staged.unlink(missing_ok=True)
    finally:
        _LOCK.release()


def _copy(target, project, options, progress, cancel):
    try:
        check_cancel(cancel)
        profile = _profile(project,options,allow_short=True)
        cache = Cache(project)
        movie = _movie(project,profile,cancel)
    except ExportCancelled:
        raise
    except (EngineError,OSError,ValueError,TypeError,KeyError,_Unavailable):
        return False
    # Protect the source through verification and atomic publication. No hard
    # links to the cache: a user edit of the exported file cannot change a hit.
    with lease(movie):
        if not _valid(cache,movie,profile,cancel):
            return False
        try:
            size = movie.stat().st_size
            digest = movie.with_suffix(".sha256").read_bytes()
            src = movie.open("rb")
        except OSError:
            return False
        try:
            with src, destination(target,cancel) as temporary:
                checksum = hashlib.sha256()
                copied = 0
                with temporary.open("wb") as out:
                    while True:
                        check_cancel(cancel)
                        data = src.read(_BUFFER)
                        if not data:
                            break
                        out.write(data)
                        checksum.update(data)
                        copied += len(data)
                        if progress:
                            progress(.99*copied/max(1,size))
                    out.flush()
                    os.fsync(out.fileno())
                check_cancel(cancel)
                if size != copied or checksum.hexdigest().encode("ascii") != digest:
                    raise _Unavailable()
                try:
                    if movie != _movie(project,profile,cancel):
                        raise _Unavailable()
                except ExportCancelled:
                    raise
                except (EngineError,OSError,ValueError,TypeError,KeyError) as exc:
                    raise _Unavailable() from exc
        except _Unavailable:
            return False
        if progress:
            progress(1.)
        if options.get("cache_progress"):
            options["cache_progress"](1.)
        return True


def _busy(editor):
    from .title_scenes import titles_busy
    if titles_busy(editor):
        return True
    host = editor.host
    if getattr(host,"busy",False) or getattr(host,"editor",editor) is not editor:
        return True
    shell = getattr(host,"shell",None)
    if shell and shell.is_busy():
        return True
    # The two export surfaces display live coverage. Merely watching them
    # must never suspend the job they are observing. The export writer
    # itself (including "continue in background") always takes precedence.
    sheet = getattr(editor, "_export_dialog", None)
    popup = getattr(editor, "_export_preferences", None)
    if getattr(sheet, "task", None) is not None:
        return True
    active = QApplication.activeModalWidget()
    if active is not None and (active is not sheet or sheet.phase != "options"):
        return True
    active = QApplication.activePopupWidget()
    if active is not None and active is not popup:
        return True
    if getattr(editor.doc,"_gesture",None) is not None or editor.monitor.playing:
        return True
    canvas = getattr(editor.monitor,"canvas",None)
    if (getattr(editor.timeline,"drag",None) or getattr(canvas,"drag",None)
            or getattr(canvas,"crop",None) is not None):
        return True
    slider = getattr(editor.monitor, "slider", None)
    if slider and slider.isSliderDown():
        return True
    media = getattr(getattr(editor,"library",None),"media",None)
    if media and (media.player.isPlaying() or getattr(media,"session",None) is not None):
        return True
    # jobs.done also owns read-only coverage polls and filmstrip thumbnails.
    # They must not continuously restart the inactivity delay.
    return any(getattr(editor,name,None) for name in (
        "_manual_save","_auto_job","_ai_job","_mcp_job","_preparing","_closing"))


class BackgroundExport:
    """Qt-thread scheduler. Only copy_ready is called on the foreground export worker."""
    def __init__(self, editor, on_state_change=None):
        self.editor = editor
        self._on_state_change = on_state_change
        self.state = "idle"
        self.progress = 0.
        self.error = ""
        self._ready_path = None
        self._check_after = 0.
        self._job = self._future = None
        self._closed = False
        self._armed = False
        self._restore_pending = False
        self._skim_epoch = None
        self._stamp = None
        self._due = monotonic()+_IDLE
        self._root = Path(editor.cache_dir)/"segments"
        self._enabled = self._allowed()
        self._timer = QTimer(editor if isinstance(editor,QObject) else None)
        self._timer.setInterval(350)
        self._timer.timeout.connect(self.advance)
        if _interactive():
            self._restore_pending = self._enabled
            self._timer.start()

    @property
    def ready(self):
        return self.state == "ready"

    def _allowed(self):
        settings = self.editor.settings
        return (settings.value("cache/enabled",True,type=bool) and
                settings.value("cache/background",True,type=bool))

    def _cancel(self):
        if self._job:
            self._job.stop.set()
            if self._job.phase == "rendering":
                self.progress = self._job.committed
        if self._future:
            self._future.cancel()
        self._due = monotonic()+_IDLE

    def pause(self):
        """Yield immediately to an edit, preview or recording, retaining completed work."""
        if self._closed:
            return
        self._armed = True
        self._cancel()
        if not self.ready:
            self.state = "busy"

    def take_open_section(self):
        """Transfer a running encoder before foreground export cancels idle work."""
        job, future = self._job, self._future
        if (not job or not future or job.stop.is_set() or job.phase != "rendering"
                or job.frames is None or future.done()):
            return None
        job.checkpoint.set()
        self._job = self._future = None

        def finish(cancel):
            # Wait on the foreground worker only. The UI stays responsive.
            deadline = monotonic() + .5
            try:
                while not future.done() and (remaining := deadline - monotonic()) > 0:
                    check_cancel(cancel)
                    wait((future,), timeout=min(.025, remaining))
            finally:
                job.stop.set()
        return finish

    def arm(self):
        """Showing export settings should not interrupt an existing writer."""
        if not self._closed and self._enabled:
            self._armed = True

    def refresh(self):
        """Invalidate the displayed result only. Old complete segments remain reusable."""
        if self._closed:
            return
        self._enabled = self._allowed()
        self._cancel()
        self._armed = True
        self._stamp = None
        self._ready_path = None
        self.progress = 0.
        self.error = ""
        self.state = "idle" if self._enabled else "disabled"

    def disarm(self):
        self.refresh()
        self._armed = False
        self._restore_pending = False

    def close(self):
        self._closed = True
        self._timer.stop()
        self._cancel()

    def _collect(self):
        if self._future is None:
            return
        if not self._future.done():
            if not self._job.stop.is_set():
                if self._job.phase != "checking":
                    self.state = self._job.phase
                    self.progress = self._job.committed
            return
        job, future = self._job,self._future
        self._job = self._future = None
        if job.stop.is_set() or future.cancelled():
            return
        try:
            path = future.result()
            if job.phase == "checking":
                path, self.progress = path
                if path is None:
                    return
        except ExportCancelled:
            self._due = monotonic()+_IDLE
            self.state = "idle"
        except _Full:
            self.state = "full"
            self._due = monotonic()+60
        except _Partial:
            self.progress = job.committed
            self.state = "partial"
            self._armed = False
        except _Unavailable:
            self.state = "idle"
            self._armed = False
        except Exception as exc:
            self.state = "failed"
            self.error = str(exc) or type(exc).__name__
            self._armed = False
            _LOG.debug("Background export deferred", exc_info=True)
        else:
            self._ready_path = path
            self.state = "ready"
            self.progress = 1.
            self.error = ""

    def advance(self):
        """One non-blocking control tick. Never decode or inspect media on the GUI thread."""
        if self._closed:
            return
        if self.editor.is_closed:
            self.close()
            return
        previous = self.state
        try:
            self._advance()
        except Exception as exc:
            self._cancel()
            self.state = "failed"
            self.error = str(exc) or type(exc).__name__
            self._armed = False
            _LOG.debug("Background export unavailable",exc_info=True)
        if self.state != previous and self._on_state_change is not None:
            self._on_state_change()

    def _advance(self):
        editor = self.editor
        settings = editor.settings
        project = editor.doc.data
        options = _options(settings,project,probe=False)
        hardware = settings.value("export/hardware",True,type=bool)
        cache = editor.cache_config()
        allowed = self._allowed() and cache.get("enabled",True)
        stamp = (editor.doc.revision,tuple(options.values()),hardware,allowed,
                 cache.get("project_id"),cache.get("limit_gb"))
        if self._stamp is not None and self._stamp != stamp:
            self.refresh()
        self._stamp = stamp
        self._enabled = allowed
        self._collect()
        if not allowed or options["codec"]=="aac" or not _interactive():
            self._cancel()
            self.state = "disabled"
            return
        if editor.monitor.playing:
            self._armed = True
        if self.ready and monotonic()>=self._check_after:
            self._check_after = monotonic()+3
            # Local cache eviction may happen in a different settings dialog.
            if not self._ready_path.is_file() or not self._ready_path.with_suffix(".sha256").is_file():
                self.disarm()
        if self.ready:
            return
        # Short projects never start an idle render. A complete movie from
        # foreground export is still eligible for lookup and verified copying.
        short = project["duration"] < 10
        if short or not self._armed:
            if short:
                self.state = "short"
            if self._restore_pending and self._future is None and not _busy(editor):
                self._restore_pending = False
                snapshot = editor.render_doc()
                if Path(snapshot["_cache"]["root"]) == self._root:
                    snapshot["hardware_encoding"] = hardware
                    self._job = _Task(phase="checking")
                    self._future = jobs.pool.submit(_restore,snapshot,options,self._job.stop.is_set)
            return
        self._restore_pending = False
        # A stationary timeline hover keeps the skim frame visible. As in
        # EditorExportPreparation, yield only when the hover time changes.
        canvas = getattr(editor.monitor, "canvas", None)
        epoch = getattr(editor.monitor,"epoch",0) if getattr(canvas,"skimming",False) else None
        busy = epoch != self._skim_epoch or _busy(editor)
        self._skim_epoch = epoch
        if busy or not _on_ac():
            self._cancel()
            self.state = "busy" if busy else "battery"
            return
        if self._future is not None or monotonic() < self._due:
            return
        snapshot = editor.render_doc()
        if Path(snapshot["_cache"]["root"]) != self._root:
            self.state = "disabled"
            self._armed = False
            return
        snapshot["hardware_encoding"] = hardware
        if _beauty(snapshot):
            profile = _profile(snapshot, options)
            if beauty_sections(snapshot, profile) == [(0, profile.total)]:
                self._armed = False
                self.state = "beauty"
                return
        self._job = _Task()
        self._future = jobs.pool.submit(_prepare,self._job,snapshot,options)
        self.progress = 0.
        self.state = "rendering"

    @property
    def rendering_range(self):
        task=self._job
        return (task.rendering_range if task is not None and not task.stop.is_set()
                and self.state == "rendering" else None)

    @property
    def rendering_frames(self):
        return self._job.frames if self.rendering_range else None

    def check_export(self):
        """Re-query the current edit, which may have changed during export."""
        self.disarm()
        self._restore_pending = self._enabled

    def movie_writer(self, project, options, cancel):
        """Bind a foreground writer to the input identities before encoding."""
        config = project.get("_cache") or {}
        if (self._closed or not self._enabled or not config.get("enabled",True)
                or Path(config.get("root") or "") != self._root or _beauty(project)):
            return None
        try:
            profile = _profile(project,options,allow_short=True)
            movie = _movie(project,profile,cancel)
        except ExportCancelled:
            raise
        except (EngineError,OSError,ValueError,TypeError,KeyError,_Unavailable):
            return None

        def store(source):
            try:
                size = source.stat().st_size
                cache = Cache(project)
                if self._closed or not self._enabled or not size or size + 64 > cache.limit:
                    return
                folder = cache.setup("export")
                _room(folder,size)
                staged = folder / (".dogsc-mix-"+uuid4().hex+".mp4")
                try:
                    with source.open("rb") as src, staged.open("xb") as dst:
                        while chunk := src.read(_BUFFER):
                            check_cancel(cancel)
                            dst.write(chunk)
                    if (not self._closed and self._enabled and staged.stat().st_size == size
                            and movie == _movie(project,profile,cancel)):
                        cache.commit(staged,movie,cancel=cancel)
                finally:
                    staged.unlink(missing_ok=True)
            except ExportCancelled:
                raise
            except Exception:
                # A full or unavailable cache must never prevent delivery.
                _LOG.debug("Finished movie cache unavailable",exc_info=True)
        return store

    def copy_ready(self, target, project, options, progress=None, cancel=None):
        """Worker-safe checked fast path. Return False to call the usual encoder."""
        check_cancel(cancel)
        config = project.get("_cache") or {}
        if (self._closed or not self._enabled or not config.get("enabled",True)
                or Path(config.get("root") or "") != self._root or _beauty(project)
                or Path(target).suffix.lower() != ".mp4"):
            return False
        return _copy(Path(target),project,options,progress,cancel)


