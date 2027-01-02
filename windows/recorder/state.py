"""Recorder preferences, project path reservation and worker serialization."""
from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QObject, QPoint, Qt, Signal, Slot

DEFAULTS = {
    "mode": "display", "position": None,
    "microphone": False, "microphone_id": "", "microphone_name": "", "camera": False, "camera_id": "",
    "system_audio": True, "audio_scope": "all",
    "countdown": 0, "open_editor": False, "fps": 60, "codec": "hevc",
    "resolution": "native", "compact_window": False, "pointer": True, "keyboard": False,
    "mirror": True, "beauty": 0, "whitening": 0, "beauty_last": 25, "whitening_last": 10,
    "hide_desktop": False, "hide_taskbar": False,
    "camera_resolution": "auto", "camera_shape": "circle",
    "camera_overlay": True, "studio_prompt": False, "memo": "", "memo_speed": 100,
    "memo_size": 22, "memo_opacity": 92, "memo_position": None, "memo_open": False,
    "memo_width": 390, "memo_height": 420, "memo_lines": 3, "memo_warning": False,
    "memo_x": .5, "memo_y": .04,
    "studio_position": None, "studio_width": 0, "studio_height": 0,
    "folder": "", "introduced": False, "show_guide": True, "last_pending": "", "pending_tail": "",
    "key/start": "", "key/stop": "", "key/pause": "", "key/marker": "Ctrl+Alt+M",
}
CHOICES = {
    "mode": ("display", "window", "region", "device", "camera"), "countdown": (0, 3, 5),
    "fps": (30, 60), "codec": ("hevc", "h264", "prores"), "resolution": ("native", "4k", "1080p"),
    "audio_scope": ("all", "window"),
    "camera_shape": ("circle", "square", "source"),
    "memo_lines": (1, 2, 3),
}
CAMERA_SIZES = {"auto": None, "720p": (1280, 720), "1080p": (1920, 1080), "4k": (3840, 2160)}
CAMERA_KEYS = {size:name for name,size in CAMERA_SIZES.items() if size}


def camera_size(key):
    """Read legacy quality keys and advertised long-edge×short-edge pairs."""
    if not isinstance(key,str):
        return None
    if key in CAMERA_SIZES:
        return CAMERA_SIZES[key]
    match = re.fullmatch(r"([1-9][0-9]{0,3})x([1-9][0-9]{0,3})",key)
    if match:
        w,h = map(int,match.groups())
        if 2<=h<=w<=8192 and not (w%2 or h%2):
            return w,h
    return None


def valid_choice(name,value):
    if name=="camera_resolution":
        return value=="auto" or camera_size(value) is not None
    return name not in CHOICES or value in CHOICES[name]


class Preferences:
    """Keep user settings separate from project data and from authored properties."""
    def __init__(self, settings, default_folder):
        self.settings = settings
        self.default_folder = Path(default_folder).expanduser()
        self.title = ""
        self._studio = None

    def begin_studio(self):
        """The single-camera studio borrows the camera without changing setup."""
        self._studio = {key:self.get(key) for key in ("camera_id","camera_resolution")}

    def end_studio(self):
        self._studio = None

    def _inherited_pointer(self):
        from studio.scene_store import DEFAULT, by_id
        preset = by_id(self.settings, self.settings.value(DEFAULT, ""))
        return not preset or preset["style"].get("cursor") not in ("none", "hidden", "system.hidden")

    def get(self, name):
        if self._studio is not None and name in self._studio:
            return self._studio[name]
        default = DEFAULTS[name]
        key = "recorder/" + name
        if name == "pointer" and not self.settings.contains(key):
            return self._inherited_pointer()
        try:
            if default is None:
                value = self.settings.value(key)
                return value if isinstance(value, QPoint) else None
            value = self.settings.value(key, default, type=type(default))
        except (ValueError, TypeError, OverflowError):
            return default
        if not valid_choice(name,value):
            return default
        if name in ("beauty", "whitening", "beauty_last", "whitening_last"): return max(0, min(100, value))
        return value

    def set(self, name, value):
        if name not in DEFAULTS:
            raise KeyError(name)
        if not valid_choice(name,value):
            raise ValueError(f"Unsupported recorder preference {name}={value!r}")
        if (name=="camera_id" and self.get(name)!=value) or (name=="camera" and not value):
            # CaptureSetupController.setCamera resets a format when a device
            # changes or is turned off. A studio override stays session-local.
            self.set("camera_resolution","auto")
        if self._studio is not None and name in self._studio:
            self._studio[name] = value
            return
        if name=="microphone_id" and value!=self.get(name):
            self.settings.remove("recorder/microphone_name")
        if name == "pointer" and value == self._inherited_pointer():
            self.settings.remove("recorder/pointer")
            return
        self.settings.setValue("recorder/"+name, value)

    def choose_microphone(self, device_id, name):
        """Match chooseMicrophone. Only an explicit choice stores a display name."""
        self.set("microphone_id",device_id)
        self.set("microphone_name",name if device_id else "")

    def pending(self):
        """Preserve earlier takes when a new recording starts before recovery."""
        head = self.get("last_pending")
        try:
            tail = json.loads(self.get("pending_tail") or "[]")
        except (TypeError,ValueError):
            tail = []
        values = [head] + (tail if isinstance(tail,list) else [])
        return list(dict.fromkeys(Path(v) for v in values if isinstance(v,str) and v))

    def _save_pending(self, paths):
        self.set("last_pending", str(paths[0]) if paths else "")
        self.set("pending_tail", json.dumps([str(p) for p in paths[1:]],ensure_ascii=False) if len(paths)>1 else "")
        self.settings.sync()

    def track_pending(self, folder):
        path = Path(folder)
        self._save_pending([path] + [p for p in self.pending() if p != path])

    def finish_pending(self, folder, *, retry_later=False):
        path = Path(folder)
        pending = self.pending()
        if path not in pending:
            return
        pending.remove(path)
        if retry_later:
            pending.append(path)
        self._save_pending(pending)

    @property
    def folder(self):
        value = self.get("folder")
        return Path(value).expanduser() if value else self.default_folder

    def capture_options(self, target):
        mode = target.mode
        camera = self.get("camera_id") if self.get("camera") and mode != "camera" else None
        compact = mode == "window" and self.get("codec") == "hevc" and self.get("compact_window")
        return dict(mode=mode, target_id=target.target_id, region=target.region,
                    window_pid=getattr(target,"window_pid",0) if mode=="window" else 0,
                    display_name=getattr(target,"display_name","") if mode in ("display","region") else "",
                    display_rect=getattr(target,"display_rect",None) if mode in ("display","region") else None,
                    fps=self.get("fps"), quality="standard" if compact else "high",
                    codec=self.get("codec"), resolution=self.get("resolution"),
                    audio_scope=self.get("audio_scope") if mode == "window" else "all",
                    microphone=self.get("microphone_id") if self.get("microphone") else None,
                    system_audio=self.get("system_audio") and mode != "camera",
                    camera=camera, camera_resolution=camera_size(self.get("camera_resolution")),
                    camera_mirror=self.get("mirror"), camera_beauty=self.get("beauty")/100,
                    camera_whitening=self.get("whitening")/100,
                    keyboard=self.get("keyboard") and mode in ("display", "window", "region"),
                    # RecordingPointerChoice controls initial visibility. The
                    # editable track is kept for desktop sources only.
                    cursor=mode in ("display", "window", "region"),
                    cursor_visible=self.get("pointer") if mode in ("display", "window", "region") else None)


def clean_title(title):
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", str(title).strip()).strip(" .")
    if name.lower().endswith(".dogscproject"):
        name = name[:-len(".dogscproject")].strip(" .")
    if re.fullmatch(r"(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?", name, re.I):
        name = "_"+name
    return name[:90].rstrip(" .")


def review_title(draft, original):
    """RecordingProjectNaming.reviewTitle, with Windows filename rules."""
    if draft is None or draft.strip() == original:
        return original
    value = re.sub(r"(?i)\.dogscproject$", "", draft.strip())
    value = re.sub(r"[\x00\t\n\r\v\f\x85\u2028\u2029]", " ", value)
    value = re.sub(r'^[\s.]+', '', value)
    return clean_title(re.sub(r'[\\/:?%*|"<>]', "-", value)) or original


def reserve_folder(parent, title=""):
    """Reserve instead of check-then-create. No take can overwrite a previous one."""
    name = clean_title(title) or datetime.now().strftime("DogSC %Y-%m-%d %H-%M-%S")
    parent = Path(parent).expanduser().resolve()
    parent.mkdir(parents=True, exist_ok=True)
    for i in range(1, 10001):
        path = parent / ((name if i == 1 else f"{name} ({i})") + ".dogscproject")
        try:
            path.mkdir()
            return path
        except FileExistsError:
            continue
    raise FileExistsError(parent / (name + ".dogscproject"))


class Jobs(QObject):
    """Release a preview before opening the same device for a recording.

    Enumeration has a separate worker since slow hardware discovery must never
    hold up Stop. All callbacks are explicitly marshalled to the GUI thread.
    """
    delivered = Signal(object, object)

    def __init__(self, parent):
        super().__init__(parent)
        self._capture = ThreadPoolExecutor(1, thread_name_prefix="DogSC-control")
        self._catalogue = ThreadPoolExecutor(2, thread_name_prefix="DogSC-devices")
        self._open = True
        self.delivered.connect(self._accept, Qt.ConnectionType.QueuedConnection)

    def run(self, task, callback=None, *, catalogue=False):
        if not self._open: return
        pool = self._catalogue if catalogue else self._capture
        future = pool.submit(task)
        if callback is not None:
            def finished(result):
                if self._open:
                    self.delivered.emit(callback, result)
            future.add_done_callback(finished)

    @Slot(object, object)
    def _accept(self, callback, future):
        if not self._open or future.cancelled():
            return
        try:
            value = future.result()
        except Exception as ex:
            callback(None, ex)
        else:
            callback(value, None)

    def close(self):
        self._open = False
        self._catalogue.shutdown(wait=False, cancel_futures=True)
        self._capture.shutdown(wait=False)
