"""Manual timeline previews. Their 60 Hz ranges are separate from delivery jobs."""

from collections import deque

from engine import clear_cache, prepare_preview, preview_ranges
from engine.timeline_preview import frames, spans, subtract
from .jobs import Job
from .timeline_movement import end


def allowed(editor):
    dialog = getattr(editor, "_export_dialog", None)
    shell = getattr(getattr(editor, "host", None), "shell", None)
    return not getattr(dialog, "task", None) and not (shell and shell.is_busy())


def requested(targets):
    return frames([(e["start"], end(e)) for e in targets if e.get("duration", 0) > 0])


def _drop_scan(editor):
    if editor._cache_task:
        editor._cache_task.cancel()
        editor._cache_task = None


def check(editor):
    if editor.is_closed or editor._preparing:
        return
    _drop_scan(editor)
    if not editor.cache_config()["enabled"]:
        editor.timeline.cache_ranges = []
        editor.timeline.update()
        return
    revision = editor.doc.revision
    data = editor.render_doc()

    def ready(ranges):
        if editor._cache_task is not job:
            return
        # BackgroundExport._busy observes this slot. A delivered probe must
        # release it even on failure or a revision change.
        editor._cache_task = None
        if not editor.is_closed and revision == editor.doc.revision:
            editor.timeline.cache_ranges = ranges
            editor.timeline.update()

    job = Job(lambda progress, cancel: preview_ranges(data, cancel=cancel), ready, lambda exc: ready([]))
    editor._cache_task = job


def cancel(editor):
    if editor._preparing:
        job, editor._preparing = editor._preparing, None
        job.cancel()
    editor.timeline.cache_inflight = []
    editor.timeline.cache_writing = None
    editor.timeline.update()


def prepare(editor, cmd, targets):
    if editor._preparing:
        cancel(editor)
        return
    if cmd == "cancel_cache" or not allowed(editor):
        return
    from .title_scenes import wait_titles
    if cmd != "clear_preview" and not wait_titles(editor):
        return
    if not editor.cache_config()["enabled"]:
        editor.host.app_settings("cache")
        return
    data = editor.render_doc()
    revision = editor.doc.revision
    duration = data["duration"]
    selected = editor.doc.selected() if targets is None else targets
    wanted = frames(None, duration) if cmd == "prepare_all" else requested(selected)
    ranges = spans(wanted, duration)
    if not ranges:
        raise ValueError("请选择预渲染范围。")
    editor.cache_timer.stop()
    _drop_scan(editor)
    editor.background_export.pause()
    timeline = editor.timeline
    clearing = cmd == "clear_preview"
    pending = subtract(wanted, frames(timeline.cache_ranges, duration))
    timeline.cache_inflight = [] if clearing else spans(pending, duration)
    timeline.cache_writing = None
    timeline.update()
    messages = deque()

    def worker(progress, stopped):
        if clearing:
            clear_cache(data, scope="preview", ranges=ranges, cancelled=stopped)
            return preview_ranges(data, cancel=stopped)

        def post(writing, start, stop):
            messages.append((writing, start, stop))
            progress(0.)

        return prepare_preview(data, ranges, cancel=stopped,
                               block_started=lambda a,b: post(True, a, b),
                               block_ready=lambda a,b: post(False, a, b))

    def advance(_):
        if (editor._preparing is not job or editor.is_closed or job.cancelled.is_set()
                or editor.doc.revision != revision):
            return
        while messages:
            writing, a, b = messages.popleft()
            if writing:
                timeline.cache_writing = (a, b)
            else:
                timeline.cache_writing = None
                present = frames([*timeline.cache_ranges, (a,b)], duration)
                timeline.cache_ranges = spans(present, duration)
                timeline.cache_inflight = spans(subtract(wanted, present), duration)
        timeline.update()

    def ready(result):
        if editor._preparing is not job:
            if (not editor.is_closed and editor._preparing is None and not editor._cache_task
                    and job.cancelled.is_set() and editor.doc.revision == revision):
                # A cancellation just after a commit still leaves that complete
                # piece available. Rescan without blocking a newer request.
                editor.cache_timer.start(150)
            return
        editor._preparing = None
        if editor.is_closed:
            return
        timeline.cache_inflight = []
        timeline.cache_writing = None
        if editor.doc.revision == revision and not job.cancelled.is_set() and result is not None:
            timeline.cache_ranges = result
        else:
            # Committed pieces stay valid even if the next piece was cancelled.
            check(editor)
        timeline.update()

    def fail(exc):
        if editor._preparing is job and not editor.is_closed and not job.cancelled.is_set():
            editor.notify(str(exc))
        ready(None)

    job = Job(worker, ready, fail, advance)
    editor._preparing = job

