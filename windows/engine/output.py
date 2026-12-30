"""Output interval and atomic publication shared by WAV, M4A and MP4."""
from __future__ import annotations

import math
import os
from contextlib import contextmanager
from pathlib import Path
from tempfile import mkstemp

from .errors import EngineError, check_cancel


def interval(project: dict, start=0, end=None):
    duration = float(project.get("duration", 0))
    start = float(start)
    end = duration if end is None else float(end)
    if not all(map(math.isfinite, (duration, start, end))) or start < 0 or end <= start:
        raise EngineError("请选择有效的导出时间范围。")
    if end > duration + 1e-6 or duration <= 0 or duration > 7 * 86400:
        raise EngineError("导出范围超出了项目时长。")
    return start, min(duration, end)


def tick_count(seconds: float, rate: float) -> int:
    """Match OutputFrameSchedule, including a real sub-frame tail."""
    value = seconds * rate
    nearest = round(value)
    if abs(value - nearest) <= 4 * max(math.ulp(value), math.ulp(nearest)):
        return nearest
    return math.ceil(value)


@contextmanager
def destination(path, cancel):
    """Commit a complete file only. Never truncate even a racing destination."""
    path = Path(path)
    check_cancel(cancel)
    if os.path.lexists(path):
        raise EngineError(f"文件已存在，请改用其他名称：{path}")
    if not path.parent.is_dir():
        raise EngineError(f"输出目录不存在：{path.parent}")
    temporary = None
    try:
        fd, name = mkstemp(dir=path.parent, prefix=".dogsc-", suffix=path.suffix)
        os.close(fd)
        temporary = Path(name)
        yield temporary
        check_cancel(cancel)
        if temporary.stat().st_size == 0:
            raise EngineError("没有写入有效数据。")
        if os.name == "nt":
            # Windows rename fails when another process has claimed this name.
            temporary.rename(path)
        else:
            # POSIX rename would silently overwrite an existing path.
            os.link(temporary, path)
    except FileExistsError as exc:
        raise EngineError(f"文件已存在，请改用其他名称：{path}") from exc
    except OSError as exc:
        raise EngineError(f"输出失败，无法写入 {path}：{exc}") from exc
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)

