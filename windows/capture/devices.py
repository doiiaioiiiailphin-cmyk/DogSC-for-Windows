"""Win32 discovery and physical-pixel geometry. Device discovery never starts capture."""
from __future__ import annotations

import ctypes as c
from ctypes import wintypes as w
from contextlib import contextmanager
import os

from .model import CaptureConfig, CaptureError, Device, Rect

if os.name == "nt":
    user = c.WinDLL("user32", use_last_error=True)
    dwm = c.WinDLL("dwmapi")
    kernel = c.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
    kernel.OpenProcess.restype = w.HANDLE
    kernel.QueryFullProcessImageNameW.argtypes = [w.HANDLE, w.DWORD, w.LPWSTR, c.POINTER(w.DWORD)]
    kernel.CloseHandle.argtypes = [w.HANDLE]
    MON_PROC = c.WINFUNCTYPE(w.BOOL, w.HMONITOR, w.HDC, c.POINTER(w.RECT), w.LPARAM)
    WIN_PROC = c.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    user.EnumDisplayMonitors.argtypes = [w.HDC, c.POINTER(w.RECT), MON_PROC, w.LPARAM]
    user.EnumWindows.argtypes = [WIN_PROC, w.LPARAM]
    user.GetMonitorInfoW.argtypes = [w.HMONITOR, c.c_void_p]
    user.GetWindowThreadProcessId.argtypes = [w.HWND, c.POINTER(w.DWORD)]
    user.IsWindowVisible.argtypes = user.IsIconic.argtypes = [w.HWND]
    user.GetWindowRect.argtypes = [w.HWND, c.POINTER(w.RECT)]
    user.GetWindowTextLengthW.argtypes = [w.HWND]
    user.GetWindowTextW.argtypes = [w.HWND, w.LPWSTR, c.c_int]
    user.GetWindowLongPtrW.argtypes = [w.HWND, c.c_int]
    user.GetWindowLongPtrW.restype = c.c_ssize_t
    user.GetClassLongPtrW.argtypes = [w.HWND, c.c_int]
    user.GetClassLongPtrW.restype = c.c_size_t
    user.SetWindowDisplayAffinity.argtypes = [w.HWND, w.DWORD]
    user.GetWindowDisplayAffinity.argtypes = [w.HWND, c.POINTER(w.DWORD)]
    user.SetThreadDpiAwarenessContext.argtypes = [c.c_void_p]
    user.SetThreadDpiAwarenessContext.restype = c.c_void_p
    dwm.DwmGetWindowAttribute.argtypes = [w.HWND, w.DWORD, c.c_void_p, w.DWORD]


class _MonitorInfo(c.Structure):
    _fields_ = [("size", w.DWORD), ("monitor", w.RECT), ("work", w.RECT),
                ("flags", w.DWORD), ("device", w.WCHAR * 32)]


def _windows() -> None:
    if os.name != "nt":
        raise CaptureError("录制需要 Windows 10 2004 或更新版本。")


@contextmanager
def physical_pixels():
    _windows()
    previous = user.SetThreadDpiAwarenessContext(-4)  # PER_MONITOR_AWARE_V2
    try:
        yield
    finally:
        if previous:
            user.SetThreadDpiAwarenessContext(previous)


def _rect(value: w.RECT) -> Rect:
    return value.left, value.top, value.right - value.left, value.bottom - value.top


def _monitor(handle: int) -> Device | None:
    info = _MonitorInfo()
    info.size = c.sizeof(info)
    if not user.GetMonitorInfoW(handle, c.byref(info)):
        return None
    rect = _rect(info.monitor)
    d = info.device
    number = d.split("DISPLAY")[-1]
    name = f"显示器 {number}  ·  {rect[2]} × {rect[3]}"
    return Device(str(handle), name, rect, bool(info.flags & 1), display_name=d)


def _check_display(config: CaptureConfig, device: Device | None) -> None:
    if (not device or device.id != str(config.target_id)
            or (config.display_name and device.display_name.casefold() != config.display_name.casefold())
            or (config.display_rect is not None and device.rect != config.display_rect)):
        raise CaptureError("显示器不可用，请重新选择。")


def verify_display(config: CaptureConfig) -> None:
    """Check just the chosen HMONITOR in the recording worker's physical pixel context."""
    _check_display(config, _monitor(int(config.target_id)))


def list_displays() -> list[Device]:
    _windows()
    devices = []

    @MON_PROC
    def add(handle, _dc, _rect_ptr, _arg):
        device = _monitor(handle)
        if device:
            devices.append(device)
        return True

    with physical_pixels():
        if not user.EnumDisplayMonitors(None, None, add, 0):
            raise CaptureError("无法枚举显示器。")
    return sorted(devices, key=lambda d: (not d.primary, d.rect[0], d.rect[1]))


def _pid(hwnd: int) -> int:
    value = w.DWORD()
    user.GetWindowThreadProcessId(hwnd, c.byref(value))
    return int(value.value)


def _window_rect(hwnd: int) -> Rect | None:
    bounds = w.RECT()
    # DWMWA_EXTENDED_FRAME_BOUNDS omits invisible resize margins, as WGC does.
    if (dwm.DwmGetWindowAttribute(hwnd, 9, c.byref(bounds), c.sizeof(bounds)) != 0
            and not user.GetWindowRect(hwnd, c.byref(bounds))):
        return None
    return _rect(bounds)


def window_rect(hwnd: int) -> Rect | None:
    with physical_pixels():
        if user.IsIconic(hwnd) or not user.IsWindowVisible(hwnd):
            return None
        return _window_rect(hwnd)


def _window_device(hwnd: int, include_self=False) -> Device | None:
    if not user.IsWindowVisible(hwnd) or user.IsIconic(hwnd):
        return None
    pid = _pid(hwnd)
    if not pid or not include_self and (pid == os.getpid() or user.GetWindowLongPtrW(hwnd, -20) & 0x80):
        return None
    attr = w.DWORD()
    if dwm.DwmGetWindowAttribute(hwnd, 14, c.byref(attr), c.sizeof(attr)) == 0 and attr.value:
        return None
    if user.GetWindowDisplayAffinity(hwnd, c.byref(attr)) and attr.value:
        return None
    rect = _window_rect(hwnd)
    if not rect or min(rect[2:]) < 2:
        return None
    text = c.create_unicode_buffer(min(user.GetWindowTextLengthW(hwnd), 1023) + 1)
    user.GetWindowTextW(hwnd, text, len(text))
    name = text.value.strip()
    if not name and not include_self:
        return None
    return Device(str(hwnd), name, rect, pid=pid)


def list_windows() -> list[Device]:
    _windows()
    devices = []

    @WIN_PROC
    def add(hwnd, _arg):
        device = _window_device(hwnd)
        if device is not None:
            devices.append(device)
        return True

    with physical_pixels():
        if not user.EnumWindows(add, 0):
            raise CaptureError("无法列出可录制的窗口。")
    return devices


def _application_name(pid: int) -> str:
    """Only the selected process's display stem leaves this function."""
    handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ""
    try:
        image = c.create_unicode_buffer(32768)
        size = w.DWORD(len(image))
        if kernel.QueryFullProcessImageNameW(handle, 0, image, c.byref(size)):
            return os.path.splitext(os.path.basename(image.value))[0]
        return ""
    finally:
        kernel.CloseHandle(handle)


def confirmed_window(hwnd: int, pid: int) -> tuple[Device, str] | None:
    """Revalidate one confirmed HWND and its owning app without a desktop scan."""
    _windows()
    if not hwnd or not pid or _pid(hwnd) != pid:
        return None
    with physical_pixels():
        device = _window_device(hwnd)
    if device is None or device.pid != pid:
        return None
    name = _application_name(pid)
    return (device, name) if _pid(hwnd) == pid else None


def confirmed_window_icon(hwnd: int, pid: int, decode):
    """Copy an already selected HWND's borrowed class icon into local pixels.

    No executable lookup, cross-window messages or screen sampling. The HICON
    belongs to the registered class, never to the recorder.
    """
    _windows()
    if not hwnd or not pid:
        return None
    for slot in (-14, -34):  # GCLP_HICON, GCLP_HICONSM
        if _pid(hwnd) != pid:
            return None
        handle = user.GetClassLongPtrW(hwnd, slot)
        if _pid(hwnd) != pid:
            return None
        if handle:
            image = decode(handle)
            return image if _pid(hwnd) == pid else None
    return None


def list_microphones() -> list[Device]:
    from ._native import enumerate_inputs
    return enumerate_inputs("microphones")


def list_cameras() -> list[Device]:
    from ._native import enumerate_inputs
    return enumerate_inputs("cameras")


def exclude_from_capture(hwnd: int, enabled: bool = True) -> bool:
    """Only the caller's own top-level windows can set display affinity."""
    _windows()
    if not hwnd or _pid(int(hwnd)) != os.getpid():
        return False
    flag = 0x11 if enabled else 0  # WDA_EXCLUDEFROMCAPTURE, WDA_NONE
    affinity = w.DWORD()
    return bool(user.SetWindowDisplayAffinity(int(hwnd), flag)
                and user.GetWindowDisplayAffinity(int(hwnd), c.byref(affinity))
                and affinity.value == flag)


def resolve_desktop(config: CaptureConfig) -> tuple[Device, Rect]:
    """Return the selected item and a monitor-local crop, or a zero rect for full item."""
    empty = (0, 0, 0, 0)
    if config.mode == "window":
        with physical_pixels():
            try:
                handle = int(config.target_id)
            except (TypeError, ValueError):
                handle = 0
            device = _window_device(handle, include_self=True) if handle else None
            if device is None or (config.window_pid and device.pid != config.window_pid):
                raise CaptureError("所选窗口已关闭、最小化或禁止录制，请重新选择。")
            return device, empty
    devices = list_displays()
    if config.target_id:
        devices = [d for d in devices if d.id == str(config.target_id)]
    if not devices:
        raise CaptureError("显示器不可用，请重新选择。")
    if config.display_name or config.display_rect is not None:
        _check_display(config, devices[0])
    if config.mode != "region":
        return devices[0], empty
    x, y, width, height = config.region
    for device in devices:
        left, top, dw, dh = device.rect
        if left <= x and top <= y and x + width <= left + dw and y + height <= top + dh:
            return device, (x - left, y - top, width, height)
    raise CaptureError("区域必须完整位于同一块屏幕内，请重新框选。")
