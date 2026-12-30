"""One-shot recording coordinator. All sources share an explicit QPC timeline."""
from __future__ import annotations

from dataclasses import replace
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import threading
from time import monotonic, sleep
from uuid import uuid4

import av

from . import _pointer
from ._clock import TICKS, Timeline
from ._desktop import DesktopFilter, supports_desktop_filter
from ._media import AudioWriter, VideoWriter, peak
from ._microphone import MicrophoneWindow
from ._native import AudioInput, VideoInput, apartment, device_audio
from .devices import physical_pixels, resolve_desktop, verify_display
from .framing import CameraFraming
from .model import CaptureConfig, CaptureError, CaptureResult, Device


_NAMES = {"screen": "主画面", "camera": "摄像头", "pointer": "指针轨",
          "system_audio": "系统声音", "microphone": "麦克风"}


@contextmanager
def _display_context(config: CaptureConfig):
    # The handle can be reused between catalogue lookup and opening WGC.
    with physical_pixels():
        verify_display(config)
        yield


def _playable(path: Path, audio=False) -> bool:
    try:
        if not path.is_file() or path.stat().st_size == 0:
            return False
        with av.open(str(path)) as media:
            streams = media.streams.audio if audio else media.streams.video
            if not streams:
                return False
            return next(media.decode(streams[0]), None) is not None
    except (OSError, ValueError, av.FFmpegError):
        return False


class Recorder:
    """Call start and stop off the UI thread. Pause/Resume do no I/O."""
    def __init__(self, config: CaptureConfig):
        self.config = replace(config, folder=Path(config.folder).expanduser().resolve())
        self.state = "idle"
        self.error: str | None = None
        self.mic_level = self.system_level = 0.
        self._warnings = []
        self._operation = threading.Lock()
        self._lock = threading.RLock()
        self._clock = Timeline()
        self._cancel = threading.Event()
        self._release = threading.Event()
        self._started = False
        self._ready = {}
        self._threads: list[threading.Thread] = []
        self._target = Device("", "")
        self._crop = (0, 0, 0, 0)
        self._paths: dict[str, Path] = {}
        self._manifest = self.config.folder / "recovery" / "manifest.json"
        self._reserved = False
        self._journal_warned = False
        self._video: VideoWriter | None = None
        self._camera: VideoWriter | None = None
        self._framing = CameraFraming()
        self._result: CaptureResult | None = None
        self._frames_in = 0
        self._writer_counts = (0, 0)
        self._device_audio = None
        self._microphone = self.config.microphone
        self._window = None
        self._mic_ended = False
        self._keyboard_activity = 0.
        self._desktop_request = (self.config.hide_desktop,self.config.hide_taskbar,0)

    def set_desktop_filter(self, *, hide_desktop: bool, hide_taskbar: bool) -> bool:
        """Atomically request a change. All Shell work stays on the capture MTA."""
        if self.config.mode not in ("display","region"):
            return False
        if not isinstance(hide_desktop,bool) or not isinstance(hide_taskbar,bool):
            raise CaptureError("桌面录制设置无效。")
        if (hide_desktop or hide_taskbar) and not supports_desktop_filter():
            raise CaptureError("无法使用桌面录制过滤功能。")
        with self._lock:
            if self.state not in ("recording","paused"):
                return False
            if self._desktop_request[:2] != (hide_desktop,hide_taskbar):
                self._desktop_request = (hide_desktop, hide_taskbar, self._desktop_request[2]+1)
                self.config.hide_desktop = hide_desktop
                self.config.hide_taskbar = hide_taskbar
            return True

    @property
    def keyboard_last_activity(self) -> float:
        """Monotonic time of the last enabled typing hint in this take."""
        return self._keyboard_activity if self.state == "recording" and self.config.keyboard else 0.

    def _typing_activity(self):
        self._keyboard_activity = monotonic()

    @property
    def elapsed(self) -> float:
        return self._clock.elapsed

    @property
    def live_measurement(self) -> tuple[float, int, int] | None:
        """Active seconds, frames written and explicit skips in the main writer."""
        if self.state not in ("recording", "paused"):
            return None
        # One immutable snapshot per advance. Idle video, duplicates and
        # independent camera/audio tracks never increase the dropped counter.
        return (self.elapsed, *self._writer_counts)

    def camera_frame(self):
        """Return latest processed RGB image on demand. No second device is opened."""
        camera = self._camera
        if camera is None or self.state not in ("recording", "paused"):
            return None
        camera.request_rgb = True
        return camera.latest_rgb

    def microphone_window(self):
        """Follow the active camera take only. Never start another audio input."""
        with self._lock:
            if (self.config.mode != "camera" or self.state != "recording"
                    or self._microphone is None or self._mic_ended):
                return None
            if self._window is not None:
                self._window.close()
            self._window = MicrophoneWindow()
            return self._window

    def _close_window(self):
        if self._window is not None:
            self._window.close()
            self._window = None

    @property
    def warnings(self) -> list[str]:
        with self._lock:
            return list(self._warnings)

    def _warn(self, message: str):
        with self._lock:
            self._warnings.append(message)

    def _fail(self, message: str):
        with self._lock:
            if self.error is None:
                self.error = message
            self.state = "failed"
            self._close_window()
            self._clock.stop()
            self._cancel.set()
            self._release.set()

    def _reserve(self):
        cfg, root = self.config, self.config.folder
        cfg.validate()
        if (cfg.hide_desktop or cfg.hide_taskbar) and not supports_desktop_filter():
            raise CaptureError("无法使用桌面录制过滤功能。")
        if cfg.desktop:
            self._target, self._crop = resolve_desktop(cfg)
        elif cfg.mode == "device" and not cfg.target_id:
            raise CaptureError("请先选择外部采集设备。")
        if cfg.mode == "camera" and cfg.camera is not None and cfg.camera != cfg.target_id:
            raise CaptureError("人像单录只需选择一个摄像头。")
        media = root / "media"
        name = {"device": "device-0001.mov", "camera": "camera-0001.mov"}.get(
            cfg.mode, "screen-0001.mov" if cfg.codec == "prores" else "screen-0001.mp4")
        self._paths = {"screen": media / name}
        if cfg.camera is not None and cfg.mode != "camera":
            if cfg.mode == "device" and cfg.camera == cfg.target_id:
                raise CaptureError("主画面与人像不能使用同一个设备。")
            self._paths["camera"] = media / "camera-0001.mov"
        if cfg.microphone is not None:
            self._paths["microphone"] = media / "microphone.m4a"
        if cfg.system_audio:
            self._paths["system_audio"] = media / "system.m4a"
            if cfg.mode == "device":
                self._device_audio,self._microphone = device_audio(cfg.target_id,cfg.microphone)
                if not self._device_audio:
                    raise CaptureError("未找到该设备的声音输入。")
        if cfg.desktop and (cfg.cursor or cfg.keyboard):
            self._paths["pointer"] = root / "events" / "pointer.jsonl"
        root.mkdir(exist_ok=True, parents=True)
        if any(path.exists() for path in (*self._paths.values(), self._manifest, root / "project.json")):
            raise CaptureError("目标项目已存在。请新建空白项目目录，原项目不会被覆盖。")
        if shutil.disk_usage(root).free < 64 * 1024 * 1024:
            raise CaptureError("保存位置空间不足，请选择其他位置。")
        for directory in {p.parent for p in (*self._paths.values(), self._manifest)}:
            if directory.is_symlink() or directory.resolve().parent != root:
                raise CaptureError("媒体目录指向了项目之外，请使用新建项目目录。")
            directory.mkdir(exist_ok=True)
        # Persist the complete source inventory before worker launch. Recovery
        # can then distinguish a disabled input from a missing or damaged one.
        with self._manifest.open("x", encoding="utf-8") as file:
            file.write(self._journal_data("starting"))
            file.flush()
            os.fsync(file.fileno())
        self._reserved = True

    def _journal_data(self, state: str) -> str:
        path = self._paths["screen"]
        data = {
            "state": state,
            "updatedAt": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
            "screenFile": path.relative_to(self.config.folder).as_posix(),
            "sourceKind": self.config.mode,
            "targetFrameRate": self.config.fps,
            "containerMode": "fragmented-mp4",
            "fragmentIntervalSeconds": 1,
            "screenFileSize": path.stat().st_size if path.is_file() else 0,
            "tracks": {role: track.relative_to(self.config.folder).as_posix()
                       for role, track in self._paths.items()},
        }
        if self.config.desktop and self.config.cursor and self.config.cursor_visible is not None:
            data["cursorVisible"] = self.config.cursor_visible
        if self._video is not None:
            v = self._video
            data.update(encoder=v.encoder, receivedFrames=self._frames_in,
                        deliveredFrames=v.count - v.dropped, estimatedDroppedFrames=v.dropped,
                        repeatedFrames=v.duplicates, width=v.size[0], height=v.size[1])
        if "camera" in self._paths or self.config.mode=="camera":
            data.update(cameraMirror=bool(self.config.camera_mirror), cameraCrop=self._framing.crop,
                        cameraBeauty=float(self.config.camera_beauty),
                        cameraWhitening=float(self.config.camera_whitening))
        return json.dumps(data, indent=2, ensure_ascii=False)

    def _journal(self, state: str):
        if not self._reserved:
            return
        path = self._manifest.with_name("." + uuid4().hex + ".tmp")
        owned = None
        try:
            with path.open("x", encoding="utf-8") as file:
                owned = os.fstat(file.fileno())
                file.write(self._journal_data(state))
                file.flush()
                os.fsync(file.fileno())
            os.replace(path, self._manifest)
            owned = None
        except OSError as exc:
            # Repeated watch ticks must not flood a long take with warnings.
            if not self._journal_warned:
                self._journal_warned = True
                self._warn(f"无法更新录制恢复记录。{exc}")
        finally:
            if owned is not None and owned.st_ino:
                try:
                    if os.path.samestat(owned, path.lstat()):
                        path.unlink()
                except OSError:
                    pass

    def _watch(self):
        while not self._cancel.wait(4):
            try:
                if shutil.disk_usage(self.config.folder).free < 64 * 1024 * 1024:
                    self._fail("保存位置空间不足，已停止录制并尝试封尾。")
                    break
                self._journal(self.state)
            except OSError as e:
                self._fail(f"无法访问录制目录。{e}")
                break

    def _launch(self, role, job):
        def worker():
            try:
                job(role)
            except Exception as exc:
                name = "设备声音" if role=="system_audio" and self.config.mode=="device" else _NAMES[role]
                message = f"{name}录制异常。{exc}"
                if role == "screen" or not self._started:
                    self._fail(message)
                else:
                    # A disconnected microphone or webcam must not discard a
                    # working desktop stream. Deliver the readable prefix if any.
                    self._warn(message)
            finally:
                self._ready[role].set()

        self._ready[role] = threading.Event()
        t = threading.Thread(target=worker, name="DogSC-" + role, daemon=True)
        t.start()
        self._threads.append(t)

    def _await_start(self, role: str) -> bool:
        self._ready[role].set()
        self._release.wait()
        return self._started

    def start(self):
        with self._operation:
            if self.state != "idle":
                raise CaptureError("请为新一段录制创建新的 Recorder。")
            self.state = "starting"
            try:
                self._reserve()
                for role in self._paths:
                    if self._cancel.is_set():
                        break
                    job = {"screen": self._video_loop, "camera": self._video_loop,
                           "pointer": self._pointer_loop}.get(role, self._audio_loop)
                    self._launch(role, job)
                deadline = monotonic() + 18
                for role, event in self._ready.items():
                    while not event.wait(.025):
                        if self._cancel.is_set():
                            break
                        if monotonic() >= deadline:
                            raise CaptureError(f"等待{_NAMES[role]}启动超时，请检查设备权限或占用情况。")
                    if self.error:
                        raise CaptureError(self.error)
                with self._lock:
                    if self.error or self._video is None:
                        raise CaptureError(self.error or "主画面没有准备好。")
                    # Keep every fallible worker launch before the writers'
                    # start barrier. A start failure must never leave a sample
                    # in a folder the shell classifies as an unstarted take.
                    watchdog = threading.Thread(name="DogSC-storage", target=self._watch, daemon=True)
                    watchdog.start()
                    self._threads.append(watchdog)
                    self._journal("recording")
                    self._clock.start()
                    self.state = "recording"
                    self._started = True
                    self._release.set()
            except Exception as e:
                self._fail(str(e))
                self._join(5)
                self._journal("failed")
                if isinstance(e, CaptureError):
                    raise
                raise CaptureError(str(e)) from e

    def pause(self):
        with self._lock:
            if self.state == "recording":
                self._clock.pause()
                self.mic_level = self.system_level = 0.
                self.state = "paused"
                if self._window is not None:
                    self._window.reset()

    def resume(self):
        with self._lock:
            if self.state == "paused":
                self._clock.resume()
                self.state = "recording"

    def _join(self, timeout: float) -> list[str]:
        limit = monotonic() + timeout
        for t in self._threads:
            t.join(max(0., limit - monotonic()))
        return [t.name for t in self._threads if t.is_alive()]

    def stop(self) -> CaptureResult:
        with self._operation:
            if self._result is not None:
                return self._result
            if not self._started:
                raise CaptureError(self.error or "尚未开始录制。")
            with self._lock:
                self.state = "stopping"
                self._close_window()
                self._clock.stop()
                self._cancel.set()
            pending = self._join(30)
            if pending:
                self._fail("等待设备关闭超时，文件保留在项目中。" + ", ".join(pending))
                raise CaptureError(self.error)
            self.mic_level = self.system_level = 0.
            if not _playable(self._paths["screen"]):
                self._fail(self.error or f"主视频无法读取，请保留恢复目录。{self.config.folder}")
                self._journal("failed")
                raise CaptureError(self.error)
            result_tracks = {}
            for role, path in self._paths.items():
                if role == "screen":
                    continue
                if role == "pointer":
                    if path.is_file():
                        result_tracks[role] = path
                elif _playable(path, role != "camera"):
                    result_tracks[role] = path
                else:
                    self._warn(f"{_NAMES[role]}轨无法读取，已保留原文件。")
            if self.error:
                self._warn(self.error)
            if self._video.dropped:
                self._warn(f"编码负载较高，有 {self._video.dropped} 帧延长了前一帧的显示时间。")
            self._journal("failed" if self.error else "complete")
            has_camera = "camera" in result_tracks or self.config.mode=="camera"
            self._result = CaptureResult(
                screen=self._paths["screen"], duration=self._video.count / self.config.fps,
                source_kind=self.config.mode,
                width=self._video.size[0], height=self._video.size[1], fps=self.config.fps,
                encoder=self._video.encoder, warnings=self.warnings, **result_tracks,
                camera_mirror=bool(self.config.camera_mirror) if has_camera else False,
                camera_beauty=self.config.camera_beauty if has_camera else 0.,
                camera_whitening=self.config.camera_whitening if has_camera else 0.,
                camera_crop=self._framing.crop if "camera" in result_tracks else None,
                cursor_visible=self.config.cursor_visible if self.config.desktop and self.config.cursor else None,
            )
            self.state = "stopped"
            return self._result

    def _frame_count(self, logical: int) -> int:
        return max(1, (logical * self.config.fps + TICKS - 1) // TICKS)

    def _pointer_loop(self, role: str):
        _pointer.record(self._paths[role], self.config, self._target, self._clock,
                        self._cancel, lambda: self._video.size, lambda: self._await_start(role),
                        self._typing_activity if self.config.keyboard else None)

    def _video_loop(self, role: str):
        main = role == "screen"
        cfg = self.config
        mode = cfg.mode if main else "camera"
        is_camera = mode in ("camera", "device")
        target = (cfg.target_id if is_camera else self._target.id) if main else cfg.camera
        output = (DesktopFilter(self._target, self._crop, self._desktop_request)
                  if mode in ("display", "region") else nullcontext())
        size = cfg.camera_resolution if mode=="camera" else cfg.camera_size
        guard = mode in ("display", "region") and bool(cfg.display_name or cfg.display_rect)
        owner = {"window_pid": cfg.window_pid} if mode == "window" and cfg.window_pid else {}
        with (apartment(), _display_context(cfg) if guard else nullcontext(), output as desktop,
              VideoInput(mode, target, self._crop, cfg.fps, size, **owner) as source):
            if not is_camera:
                source.borrow_surface = True
            deadline = monotonic() + 10
            while not self._cancel.is_set():
                first = source.read()
                if guard:
                    verify_display(cfg)
                if desktop:
                    first = desktop.apply(first)
                if first is not None:
                    break
                if monotonic() > deadline:
                    raise CaptureError("未收到首帧，请检查所选窗口是否可见，或设备是否被占用。")
                self._cancel.wait(.008)
            else:
                return
            writer = VideoWriter(self._paths[role], first.width, first.height, cfg,
                                 camera=mode == "camera", overlay=mode == "camera")
            try:
                if is_camera and (mode == "camera" or cfg.camera is None):
                    self._camera = writer
                if main:
                    self._video = writer
                    self._frames_in = 1
                if not self._await_start(role):
                    return
                # One seed also makes a click-and-immediate-stop recording valid.
                if desktop:
                    if desktop.selected is self._desktop_request:
                        desktop.advance(writer,1,first)
                else:
                    writer.advance(1, first)
                if main:
                    self._writer_counts = (writer.count - writer.dropped, writer.dropped)
                else:
                    self._framing.observe(writer.last, 0)
                del first
                previous_span = self._clock.snapshot()[1]
                last_camera = monotonic()
                while not self._cancel.is_set():
                    logical, span = self._clock.snapshot()
                    if span is None:
                        # Do not map or retain pixels while paused.
                        frame = None
                        if desktop:
                            desktop.paused()
                        self._cancel.wait(.015)
                        previous_span = None
                        continue
                    due = writer.count / cfg.fps - logical / TICKS
                    if due > .0001:
                        # CPython 3.11 uses high-resolution waitable timers for
                        # sleep on Windows. Event.wait can quantize to 15.6 ms.
                        sleep(min(due, .008))
                        continue
                    if guard and span != previous_span:
                        verify_display(cfg)
                    if desktop and desktop.selected is not self._desktop_request:
                        desktop.select(self._desktop_request)
                    frame = source.read()
                    if frame is None and not is_camera:
                        # Brief phase tolerance when compositor vsync arrives
                        # just after this output deadline.
                        jitter = monotonic() + .0025
                        while frame is None and monotonic() < jitter and not self._cancel.is_set():
                            sleep(.0007)
                            frame = source.read()
                    if span != previous_span:
                        last_camera = monotonic()
                        previous_span = span
                        if desktop:
                            desktop.resumed()
                    if frame is not None and frame.ticks < span:
                        frame = None  # stale GPU or camera sample from a pause
                    if guard:
                        verify_display(cfg)
                    if desktop:
                        frame = desktop.apply(frame)
                    if frame is not None:
                        last_camera = monotonic()
                        if main:
                            self._frames_in += 1
                    elif is_camera and monotonic() - last_camera > 6:
                        raise CaptureError("摄像头或外接设备长时间没有返回画面。")
                    logical, current = self._clock.snapshot()
                    if current == span:
                        if desktop:
                            if desktop.selected is not self._desktop_request:
                                continue
                            if not desktop.advance(writer,self._frame_count(logical),frame):
                                self._cancel.wait(.003)
                        else:
                            writer.advance(self._frame_count(logical), frame)
                        if main:
                            self._writer_counts = (writer.count - writer.dropped, writer.dropped)
                        elif frame is not None:
                            self._framing.observe(writer.last, logical/TICKS)
                if not desktop or (desktop.selected is self._desktop_request and not desktop.fresh):
                    writer.advance(self._frame_count(self._clock.snapshot()[0]), None)
            finally:
                if self._camera is writer:
                    self._camera = None
                    writer.latest_rgb = None
                writer.close()

    def _audio_loop(self, role: str):
        system = role == "system_audio"
        device = system and self.config.mode == "device"
        loopback = system and not device
        device_id = self._device_audio if device else ("" if system else self._microphone)
        if device and not device_id:
            raise CaptureError("未找到该设备的声音输入。")
        pid = self._target.pid if loopback and self.config.audio_scope == "window" else 0
        if loopback and self.config.audio_scope == "window" and not pid:
            raise CaptureError("无法识别所选窗口的应用程序。")
        with apartment(), AudioInput(loopback, device_id, pid) as source:
            writer = AudioWriter(self._paths[role], source.rate, source.channels)
            try:
                if not self._await_start(role):
                    return
                level = 0.
                finish = None
                while True:
                    if self._cancel.is_set():
                        if finish is None:
                            finish = monotonic() + .045
                        if monotonic() >= finish:
                            break
                    packet = source.read()
                    if packet is not None:
                        feed = self._window if not system and self.state == "recording" else None
                        writer.consume(packet, self._clock, feed)
                        level = max(level * .9, peak(packet.samples))
                    else:
                        # Loopback delivers no packets during digital silence.
                        # Keep a small allowance for the shared endpoint buffer.
                        writer.pad(round((self.elapsed - .30) * writer.rate))
                        level *= .94
                        sleep(.004)
                    if self.state != "recording":
                        level = 0.
                    if system:
                        self.system_level = level
                    else:
                        self.mic_level = level
                target = self._frame_count(self._clock.snapshot()[0])
                writer.pad(round(target * writer.rate / self.config.fps))
            finally:
                if system:
                    self.system_level = 0.
                else:
                    self.mic_level = 0.
                    with self._lock:
                        self._mic_ended = True
                        self._close_window()
                writer.close()
