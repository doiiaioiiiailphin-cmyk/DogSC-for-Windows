"""Public editor actions. Audio is opened only in response to an explicit action."""
from __future__ import annotations

from pathlib import Path


def local_action(project, cache_dir, settings_dict, command, params=None,
                 progress=None, cancel=lambda: False):
    from .analysis import local_action as run
    return run(project, cache_dir, settings_dict, command, params, progress, cancel)


def voiceover(parent, project: dict, position: float, settings, cache_dir: Path) -> dict | None:
    from .voice_dialog import voiceover as record
    return record(parent, project, position, settings, cache_dir)


def paint_voiceover(painter, timeline, rect, voiceover):
    from ._voice_wave import paint_voiceover as paint
    return paint(painter, timeline, rect, voiceover)
