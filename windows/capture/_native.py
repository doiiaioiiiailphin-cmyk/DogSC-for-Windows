"""Small ctypes boundary. Native objects never cross their owning COM apartment."""
from __future__ import annotations

import ctypes as c
from contextlib import contextmanager
from functools import lru_cache
import os
from pathlib import Path
from typing import NamedTuple
from uuid import UUID

import numpy as np

from .model import CaptureError, Device, Rect

Void = c.c_void_p
Int = c.c_int
Wide = c.c_wchar_p
Callback = getattr(c, "WINFUNCTYPE", c.CFUNCTYPE)(None, Wide, Wide, Int)
P = c.POINTER
S_FALSE = 1
RPC_E_CHANGED_MODE = -2147417850


class _Video(c.Structure):
    _fields_ = [("data", P(c.c_uint8)), ("width", Int), ("height", Int),
                ("stride", Int), ("format", Int), ("ticks", c.c_int64)]


class _Audio(c.Structure):
    _fields_ = [("data", P(c.c_float)), ("count", Int), ("channels", Int),
                ("rate", Int), ("ticks", c.c_int64), ("discontinuity", Int)]


class VideoSample(NamedTuple):
    pixels: np.ndarray
    width: int
    height: int
    format: str
    ticks: int


class AudioSample(NamedTuple):
    samples: np.ndarray  # packed float32, shape (n, channels)
    ticks: int
    discontinuity: bool


@lru_cache(maxsize=1)
def library():
    if os.name != "nt":
        raise CaptureError("Windows 原生采集组件只能在 Windows 上运行。")
    path = Path(__file__).resolve().with_name("DogCapture.dll")
    try:
        dll = c.WinDLL(str(path))
    except OSError as e:
        raise CaptureError("无法加载 DogCapture.dll，请确认应用解压完整或运行 capture/build.ps1。") from e
    dll.dc_version.argtypes = []
    if dll.dc_version() != 1 or not hasattr(dll, "dc_device_audio"):
        raise CaptureError("采集组件与应用版本不匹配，请重新构建或解压。")

    def sig(name, args=(), result=Int):
        fn = getattr(dll, "dc_" + name)
        fn.argtypes, fn.restype = args, result

    sig("init")
    sig("done", result=None)
    sig("error", result=Wide)
    sig("cameras", [Callback])
    sig("microphones", [Callback])
    sig("device_audio", [Wide, Wide, Int, Callback])
    sig("screen_open", [c.c_size_t, Int, Int, Int, Int, Int, P(Void)])
    if hasattr(dll, "dc_window_open_confirmed"):
        sig("window_open_confirmed", [c.c_size_t, c.c_uint32, P(Void)])
    sig("screen_release", [Void], None)
    sig("camera_open", [Wide, Int, Int, Int, P(Void)])
    if hasattr(dll,"dc_camera_sizes"):
        sig("camera_sizes", [Void, P(Int), Int, P(Int)])
    if hasattr(dll,"dc_camera_open_preferred"):
        sig("camera_open_preferred", [Wide, Int, Int, Int, P(Void)])
        sig("camera_duration", [Void], c.c_int64)
    sig("audio_open", [Int, Wide, c.c_uint32, P(Void), P(Int), P(Int)])
    for source in ("screen", "camera", "audio"):
        sig(source + "_read", [Void, P(_Audio if source == "audio" else _Video)])
        sig(source + "_close", [Void], None)
    return dll


def _check(status: int, reason: str):
    if status < 0:
        code = status & 0xFFFFFFFF
        detail = {
            0x80070005: "访问被拒绝，请检查 Windows 隐私设置和应用授权。",
            0x88890004: "音频设备已断开或被切换。",
            0x8889000A: "音频设备正由其他应用独占。",
            0x80070490: "未找到指定设备。",
            0x800705B4: "等待设备响应超时。",
            0x887A0005: "显卡驱动已重启。",
        }.get(code)
        if not detail:
            detail = library().dc_error() or "Windows 采集组件错误。"
        raise CaptureError(f"{reason}，{detail.strip()} (0x{code:08X})")
    return status


@contextmanager
def apartment():
    dll = library()
    mode = dll.dc_init()
    # PySide's UI thread may already have an initialized STA.
    if mode != RPC_E_CHANGED_MODE:
        _check(mode, "初始化 Windows 采集环境失败")
    try:
        yield dll
    finally:
        if mode >= 0:
            dll.dc_done()


def enumerate_inputs(kind: str) -> list[Device]:
    devices = []

    @Callback
    def add(identifier, title, primary):
        devices.append(Device(identifier, title, primary=bool(primary)))

    with apartment() as dll:
        method = dll.dc_cameras if kind == "cameras" else dll.dc_microphones
        _check(method(add), "设备枚举失败")
    return sorted(devices, key=lambda d: not d.primary)


def _paired_ids(video_group: str, endpoints: list[tuple[str,str,bool]],
                microphone: str | None) -> tuple[str,str | None]:
    # The machine itself has a shared container. It cannot establish a
    # physical association between an external capture card and an input.
    def container(text):
        try:
            value = UUID(text)
        except (AttributeError, TypeError, ValueError):
            return None
        if value.int in (0, (1<<64)-1, (1<<128)-1):
            return None
        return value
    target = container(video_group)
    if target is None:
        raise CaptureError("无法识别采集设备的音频接口，请关闭设备声音或重新连接设备。")
    candidates = {key.casefold():key for key,group,_ in endpoints
                  if key and container(group)==target}
    if not candidates:
        raise CaptureError("未找到该采集设备的声音输入，请关闭设备声音或重新连接设备。")
    if len(candidates)!=1:
        raise CaptureError("该采集设备有多个声音输入，请关闭设备声音后单独选择音频输入。")
    paired = next(iter(candidates.values()))
    # Resolve both endpoint IDs before starting either capture client.
    # Pin the explicitly requested default microphone to the same snapshot.
    if microphone is not None:
        selected = {key.casefold():key for key,_,primary in endpoints if key and
                    (primary if microphone=="" else key.casefold()==microphone.casefold())}
        if len(selected)!=1:
            raise CaptureError("未找到所选麦克风。")
        microphone = next(iter(selected.values()))
        if microphone.casefold()==paired.casefold():
            raise CaptureError("设备声音与麦克风指向同一输入，请选择其他麦克风。")
    return paired,microphone


def device_audio(video_id: str, microphone: str | None) -> tuple[str,str | None]:
    endpoints = []
    @Callback
    def add(identifier, group, primary):
        endpoints.append((identifier,group,bool(primary)))
    group = c.create_unicode_buffer(40)
    with apartment() as dll:
        _check(dll.dc_device_audio(video_id,group,len(group),add),"读取采集设备音频接口失败")
    return _paired_ids(group.value,endpoints,microphone)


class _Stream:
    def __init__(self, kind: str):
        self.dll = library()
        self.handle = Void()
        self._read = getattr(self.dll, "dc_" + kind + "_read")
        self._close = getattr(self.dll, "dc_" + kind + "_close")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        if self.handle:
            self._close(self.handle)
            self.handle = Void()


class VideoInput(_Stream):
    def __init__(self, mode: str, target: str, crop: Rect, fps: int, camera_size: tuple[int, int] | None,
                 *, window_pid: int = 0):
        self.camera = mode in ("camera", "device")
        self.borrow_surface = False
        super().__init__("camera" if self.camera else "screen")
        self.frame = _Video()
        if self.camera:
            start = self.dll.dc_camera_open
            if mode=="camera" and camera_size is not None:
                start = getattr(self.dll,"dc_camera_open_preferred",start)
            status = start(target, *(camera_size or (1920,1080)), fps, c.byref(self.handle))
            _check(status, "无法打开摄像头或外部设备")
        else:
            if mode == "window" and window_pid:
                # An old DLL can still serve legacy callers, but must never
                # drop an explicit owner check supplied by the window picker.
                start = getattr(self.dll, "dc_window_open_confirmed", None)
                if start is None:
                    raise CaptureError("采集组件与应用版本不匹配，请重新构建或解压。")
                status = start(int(target), window_pid, c.byref(self.handle))
            else:
                status = self.dll.dc_screen_open(int(target), mode == "window", *crop, c.byref(self.handle))
            _check(status, "无法启动窗口或屏幕录制")

    def camera_duration(self) -> int:
        """Duration of the last delivered camera sample in 100 ns units."""
        duration = getattr(self.dll,"dc_camera_duration",None)
        return int(duration(self.handle)) if self.camera and self.handle and duration else 0

    def camera_resolutions(self) -> tuple[tuple[int, int], ...]:
        """CameraCaptureResolution.qualitySize, queried only on the active reader."""
        if not self.camera or not self.handle:
            return ()
        sizes = getattr(self.dll,"dc_camera_sizes",None)
        if sizes is None:
            return ()
        n=Int()
        if sizes(self.handle,None,0,c.byref(n))<0 or not 0<n.value<=8192:
            return ()
        capacity=n.value
        pairs=(Int*(2*capacity))()
        if sizes(self.handle,pairs,capacity,c.byref(n))<0 or not 0<n.value<=capacity:
            return ()
        choices=set()
        for i in range(n.value):
            w,h=pairs[2*i],pairs[2*i+1]
            if 2<=w<=8192 and 2<=h<=8192 and not (w%2 or h%2):
                choices.add((max(w,h),min(w,h)))
        return tuple(sorted(choices,key=lambda size:(size[0]*size[1],size[0]),reverse=True))

    def read(self) -> VideoSample | None:
        """Borrowing is private to the synchronous encoder.

        In that path WGC's CPU-readable surface stays mapped until the next
        read or close. The writer synchronously converts BGRA to independent
        YUV planes before requesting another frame. Other callers always
        receive their own copy.
        """
        f = self.frame
        status = self._read(self.handle, c.byref(f))
        if _check(status, "视频采集中断") == S_FALSE:
            return None
        try:
            h, w = f.height, f.width
            rows = h * 3 // 2 if f.format else h
            raw = np.ctypeslib.as_array(f.data, shape=(rows, f.stride))
            if f.format:
                pixels = raw[:, :w].copy()
            else:
                pixels = raw[:, :w*4].reshape(h, w, 4)
                if self.camera or not self.borrow_surface:
                    pixels = pixels.copy()
            return VideoSample(pixels, w, h, "nv12" if f.format else "bgra", f.ticks)
        finally:
            if not self.camera and not self.borrow_surface:
                self.dll.dc_screen_release(self.handle)


class AudioInput(_Stream):
    def __init__(self, loopback: bool, device_id: str = "", pid: int = 0):
        super().__init__("audio")
        rate, channels = Int(), Int()
        status = self.dll.dc_audio_open(loopback, device_id, pid, c.byref(self.handle),
                                        c.byref(rate), c.byref(channels))
        reason = "无法打开所选窗口应用声音" if pid else ("无法打开系统声音" if loopback else "无法打开麦克风")
        _check(status, reason)
        self.rate, self.channels = rate.value, channels.value
        self.packet = _Audio()

    def read(self) -> AudioSample | None:
        packet = self.packet
        if _check(self._read(self.handle, c.byref(packet)), "音频采集中断") == S_FALSE:
            return None
        samples = np.ctypeslib.as_array(packet.data, shape=(packet.count, packet.channels))
        return AudioSample(samples.copy(), packet.ticks, bool(packet.discontinuity))
