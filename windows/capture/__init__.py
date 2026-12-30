"""DogSC for Windows local screen, application, camera and audio capture."""
from .model import CaptureConfig, CaptureError, CaptureResult, Device
from .devices import (confirmed_window, confirmed_window_icon, exclude_from_capture, list_cameras,
                      list_displays, list_microphones, list_windows, window_rect)
from .preview import CameraPreview, MicMeter
from ._desktop import supports_desktop_filter
from .recording import Recorder
from .recovery import recover_recording

__all__ = [
    "CaptureConfig", "CaptureError", "CaptureResult", "Device", "Recorder",
    "list_cameras", "list_displays", "list_microphones", "list_windows",
    "exclude_from_capture", "window_rect", "confirmed_window", "CameraPreview", "MicMeter",
    "recover_recording", "supports_desktop_filter", "confirmed_window_icon",
]
