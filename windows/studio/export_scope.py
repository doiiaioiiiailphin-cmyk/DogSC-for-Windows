"""EditorExportScope.selection and validatedRange, in authored output seconds."""
from dataclasses import dataclass
import math

from .document import finish
from .theme import tr

EMPTY = "请先选择一个或多个主片段，再按 Alt+X 导出选区。"
SEPARATE = "选中的片段不连续。请按住 Shift 连选相邻片段，或分次导出。"
INVALID = "所选片段已经变化，无法确定有效的导出范围。请重新选择片段。"
NOT_READY = "时间线尚未准备完成，暂时无法导出选区。"


@dataclass(frozen=True)
class ExportScope:
    ids: tuple
    first: int | None
    region: tuple[float, float]

    def validate(self, doc):
        # An open sheet keeps its original IDs, even if focus changes. Never
        # silently shift the output to a different cut after a timeline edit.
        if _resolve(doc, self.ids, self.first is None) != self:
            raise ValueError(tr(INVALID))


def selected_scope(doc, shortcut="Alt+X"):
    if not doc.data["clips"]:
        raise ValueError(tr(NOT_READY))
    chosen = set(doc.selection)
    if not chosen:
        raise ValueError(tr(EMPTY).replace("Alt+X", shortcut))
    if chosen.difference(item["id"] for item in doc.items(auxiliary=True)):
        raise ValueError(tr(INVALID))
    # EditorView+Actions passes selectedPrimarySegmentIDs, not bounds of
    # every selected caption, sound, animation or other overlay.
    primary = {clip["id"] for clip in doc.data["clips"]} & chosen
    if primary:
        return _resolve(doc, primary, False)
    # Retain the existing standalone Windows range-marker command.
    spans = {m["id"] for m in doc.data["markers"] if m.get("duration", 0) > 0}
    if chosen <= spans:
        return _resolve(doc, chosen, True)
    raise ValueError(tr(EMPTY).replace("Alt+X", shortcut))


def _resolve(doc, ids, markers):
    ids = set(ids)
    source = doc.data["markers" if markers else "clips"]
    indices = [i for i, item in enumerate(source) if item["id"] in ids]
    if not indices or len(indices) != len(ids):
        raise ValueError(tr(INVALID))
    first, last = indices[0], indices[-1]
    items = [source[i] for i in indices]
    start = items[0]["start"]
    if markers:
        end = start
        for item in items:
            if item["start"] > end + 1e-5:
                raise ValueError(tr(SEPARATE))
            end = max(end, finish(item))
        first = None
    else:
        # Index adjacency deliberately rejects even a sub-frame gap.
        if last - first + 1 != len(ids):
            raise ValueError(tr(SEPARATE))
        end = finish(items[-1])
    limit = doc.duration
    tolerance = max(8 * math.ulp(limit), 1e-6)
    if (not all(map(math.isfinite, (start, end, limit))) or start < -tolerance
            or end > limit + tolerance or min(limit, end) <= max(0., start)):
        raise ValueError(tr(INVALID))
    return ExportScope(tuple(item["id"] for item in items), first, (max(0., start), min(limit, end)))
