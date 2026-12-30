"""Contracts shared by the recording strip, capture engine and project editor."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

Rect = tuple[int, int, int, int]


class CaptureError(RuntimeError):
    """A rejected capture request or a failure to open or preserve a recording."""


@dataclass(frozen=True, slots=True)
class Device:
    id: str
    name: str
    rect: Rect = (0, 0, 0, 0)
    primary: bool = False
    pid: int = 0
    # Win32 GDI output name for QScreen pairing, never a title or media path.
    display_name: str = ""


@dataclass(slots=True)
class CaptureConfig:
    folder: Path
    mode: str = "display"
    target_id: str = ""
    region: Rect | None = None
    fps: int = 30
    system_audio: bool = False
    microphone: str | None = None
    camera: str | None = None
    cursor: bool = True
    quality: str = "high"
    codec: str = "h264"
    resolution: str = "native"
    camera_resolution: tuple[int, int] | None = None
    camera_mirror: bool = False
    camera_beauty: float = 0.0
    camera_whitening: float = 0.0
    audio_scope: str = "all"
    bitrate: int | None = None
    keyboard: bool = False
    hide_desktop: bool = False
    hide_taskbar: bool = False
    window_pid: int = 0
    display_name: str = ""
    display_rect: Rect | None = None
    cursor_visible: bool | None = None

    def validate(self) -> None:
        if self.mode not in ("display", "window", "region", "camera", "device"):
            raise CaptureError("请指定录制来源。")
        if not isinstance(self.hide_desktop,bool) or not isinstance(self.hide_taskbar,bool):
            raise CaptureError("桌面录制设置无效。")
        if (self.hide_desktop or self.hide_taskbar) and self.mode not in ("display","region"):
            raise CaptureError("仅屏幕和区域录制支持隐藏桌面图标或任务栏。")
        if self.mode == "window" and not self.target_id:
            raise CaptureError("请先选择需要录制的窗口。")
        if type(self.window_pid) is not int or not 0 <= self.window_pid <= 0xFFFFFFFF or (
                self.window_pid and self.mode != "window"):
            raise CaptureError("请先选择需要录制的窗口。")
        if self.display_name or self.display_rect is not None:
            if self.mode not in ("display", "region") or not self.target_id:
                raise CaptureError("显示器不可用，请重新选择。")
            if self.display_rect is not None and (
                    not isinstance(self.display_rect, tuple) or len(self.display_rect) != 4
                    or not all(isinstance(n, int) for n in self.display_rect)
                    or min(self.display_rect[2:]) < 2):
                raise CaptureError("显示器不可用，请重新选择。")
        if self.mode == "region":
            if (not self.region or len(self.region) != 4
                    or not all(isinstance(n, int) for n in self.region)
                    or min(self.region[2:]) < 2):
                raise CaptureError("请拖选有效的录制区域。")
        if self.fps not in (30, 60):
            raise CaptureError("录制帧率仅支持 30 或 60 fps。")
        if self.codec not in ("h264", "hevc", "prores"):
            raise CaptureError("请选择 H.264、HEVC 或 ProRes 422。")
        if self.resolution not in ("native", "4k", "1080p"):
            raise CaptureError("请选择原始分辨率、最高 4K 或最高 1080p。")
        if self.camera_resolution is not None and (
                len(self.camera_resolution) != 2 or not all(
                    isinstance(n, int) and 2 <= n <= 8192 for n in self.camera_resolution)):
            raise CaptureError("摄像头分辨率不正确。")
        if not 0 <= self.camera_beauty <= 1 or not 0 <= self.camera_whitening <= 1:
            raise CaptureError("美颜强度应在 0 到 1 之间。")
        if self.audio_scope not in ("window", "all"):
            raise CaptureError("未知系统声音范围。")
        if self.system_audio and self.audio_scope == "window" and self.mode != "window":
            raise CaptureError("录制所选应用声音时，请先选择窗口。")
        if self.bitrate is not None and not 100_000 <= self.bitrate <= 1_000_000_000:
            raise CaptureError("录制码率应为 0.1 到 1,000 Mbps。")

    @property
    def camera_size(self) -> tuple[int, int]:
        return self.camera_resolution or (1920, 1080)

    @property
    def desktop(self) -> bool:
        return self.mode in ("window", "display", "region")

    def output_size(self, w: int, h: int) -> tuple[int, int]:
        """Fit within the selected envelope without upscaling, preserving orientation."""
        if min(w, h) < 2:
            raise CaptureError("画面尺寸过小。")
        limit = {"1080p": (1920, 1080), "4k": (3840, 2160)}.get(self.resolution)
        if not limit and self.codec == "h264":
            limit = (4096, 2304)
        if limit and h > w:
            limit = limit[::-1]
        scale = min(1., limit[0] / w, limit[1] / h) if limit else 1.
        return max(2, int(w * scale) & ~1), max(2, int(h * scale) & ~1)


@dataclass(slots=True)
class CaptureResult:
    screen: Path
    duration: float
    width: int
    height: int
    fps: int
    pointer: Path | None = None
    system_audio: Path | None = None
    microphone: Path | None = None
    camera: Path | None = None
    warnings: list[str] = field(default_factory=list)
    encoder: str = ""
    camera_mirror: bool = False
    camera_beauty: float = 0.
    camera_whitening: float = 0.
    camera_crop: tuple[float,float,float,float] | None = None
    source_kind: str = ""
    cursor_visible: bool | None = None
