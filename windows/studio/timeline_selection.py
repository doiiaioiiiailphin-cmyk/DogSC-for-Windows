"""TimelineMarqueeModel, EditorTimelineMultiSelection and primary segment ranges."""
from __future__ import annotations

from PySide6.QtCore import QRectF

from .document import track


_EXCLUDED = ("key", "marker")


def _span(ordered, anchor, target):
    try:
        lo, hi = sorted((ordered.index(anchor), ordered.index(target)))
    except ValueError:
        return None
    return ordered[lo:hi+1]


def _row_span(timeline, anchor, target):
    # EditorTimelineMultiSelection.rowSpan compares face origins, not track
    # kinds. Row.items is one packed row. Row.entries also contains overlaps.
    for row in timeline._projected:
        if row.collapsed or row.more or not any(e["id"] == anchor for e in row.items):
            continue
        ordered = [e["id"] for e in sorted(row.items,key=lambda e:e["start"])
                   if not timeline.doc.locked(e)]
        return _span(ordered,anchor,target)
    return None


def extend(timeline, item, *, additive, shift):
    doc = timeline.doc
    target = item["id"]
    selected = [e for e in doc.selected() if track(e) not in _EXCLUDED]
    chosen = [e["id"] for e in selected]
    primary = track(item) == "screen"
    candidates = [e for e in selected if (track(e) == "screen") == primary]
    if shift and candidates:
        anchor = timeline._range_anchor
        if not any(e["id"] == anchor for e in candidates):
            origin = candidates[0] if primary else min(candidates,key=lambda e:e["start"])
            anchor = origin["id"]
        if primary:
            span = _span([e["id"] for e in doc.data["clips"]],anchor,target)
        else:
            span = _row_span(timeline,anchor,target)
        if span:
            timeline._range_anchor = anchor
            doc.choose(*(chosen if additive else ()),*span,focus=target)
            return
    timeline._range_anchor = target
    if additive and target in chosen:
        chosen.remove(target)
        doc.choose(*chosen)
    else:
        doc.choose(*chosen,target,focus=target)


def reveal(doc, item):
    from engine.native_timeline import reveal as reveal_time
    return reveal_time(doc.data, item, doc.position)


def finish_overlay(timeline):
    if timeline._overlay_drag is not None:
        timeline._overlay_drag.close()
        timeline._overlay_drag = None


def drag_overlay(timeline,item,edge,delta):
    """Reuse the native drag-start snapshot through transient document rewinds."""
    from engine.native_timeline import OverlayDrag
    doc = timeline.doc
    if timeline._overlay_drag is None:
        timeline._overlay_drag = OverlayDrag(doc,item,edge)
    timings = timeline._overlay_drag.values(delta)
    if item.get("is_freeze") and edge == "right":
        from .freeze import resize_overlay
        resize_overlay(doc,item,timings[item["id"]][1])
        return
    with doc.edit("修剪" if edge else "移动效果"):
        for other in doc.selected(True):
            timing = timings.get(other["id"])
            if timing is None:
                continue
            start,length = timing
            if edge=="left" and other["type"] in ("text","image","video","audio","motion"):
                other["in"] = timeline._overlay_drag.source_start
            other.update(start=start,duration=length)
            if edge and other.get("title_scene_id"):
                from .document import update_title_span
                update_title_span(other)


def sweep(timeline,origin,pos,initial):
    doc = timeline.doc
    if timeline._sweep is None:
        monitor = getattr(timeline.window(),"monitor",None)
        if monitor is not None:
            monitor.pause()
        timeline.skim.emit(-1.)
        # Snapshot once: repainting a selected row must not change its hit box.
        targets = [(QRectF(rect),e["id"]) for rect,e in timeline.slots
                   if track(e) not in _EXCLUDED and not doc.locked(e)]
        timeline._sweep = (doc.revision,doc.selection[:],targets,doc._selection_focus)
    revision,_,targets,_ = timeline._sweep
    if doc.revision != revision:
        return
    area = QRectF(origin,pos).normalized()
    area.setWidth(max(1.,area.width()))
    area.setHeight(max(1.,area.height()))
    timeline.select_box = area
    doc.choose(*initial,*(key for rect,key in targets if rect.intersects(area)))


def finish_sweep(timeline, *, cancel=False):
    state,timeline._sweep = timeline._sweep,None
    if not state or timeline.doc.revision != state[0]:
        return
    if cancel:
        timeline.doc.choose(*state[1],focus=state[3])
        return
    selected = timeline.doc.selected()
    if selected:
        first = min(selected,key=lambda e:(track(e)!="screen",e["start"]))
        timeline._range_anchor = first["id"]
        timeline.doc.choose(*selected,focus=first["id"])
    else:
        timeline._range_anchor = None

