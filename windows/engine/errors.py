"""Public error contract shared by decoding, audio and video export."""
from collections.abc import Callable


class EngineError(RuntimeError):
    """A render, input or output failure suitable for presentation to the user."""


class ExportCancelled(EngineError):
    """The caller requested cancellation. No final file was installed."""


def check_cancel(cancel: Callable[[], bool] | None) -> None:
    if cancel is not None and cancel():
        raise ExportCancelled("操作已取消")

