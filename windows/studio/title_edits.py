"""Match the derived movie to the latest editable title, including after undo."""
from __future__ import annotations

from collections import OrderedDict
from copy import deepcopy
from pathlib import Path

from motion.placement import video_spec
from .jobs import Job, fingerprint, title_pool


def edit_job(editor):
    return next(iter(getattr(editor, "_title_edits", {}).values()), None)


def _pending(editor):
    project = getattr(getattr(editor, "doc", None), "data", {})
    for group in ("effects", "clips"):
        for item in project.get(group, ()):
            if item.get("_title_pending"):
                yield item


def edits_pending(editor):
    return bool(edit_job(editor) or next(_pending(editor), None))


def _key(project, item):
    # Paths of materialized title sources are immutable. Layout and audio edits
    # are intentionally absent, so moving a clip never restarts its renderer.
    return fingerprint((item["html_path"], item.get("properties"), item.get("elementEdits"),
                        video_spec(project, item), item.get("title_scene_id"), item.get("html_duration")))


def _install(item, files):
    item.update(files)
    item.pop("_title_pending", None)


def _schedule(editor, key, item):
    from motion.render import revise_motion
    from .title_scenes import _span
    doc = editor.doc
    source = deepcopy(item)
    spec = video_spec(doc.data, source)
    span = _span(source)
    resources, cache = editor.resources, editor.cache_dir
    jobs = editor._title_edits

    def bake(progress, cancel):
        result, _ = revise_motion(spec, resources, cache, source, edits=source.get("elementEdits", {}),
                                  title_span=span, progress=progress, cancel=cancel)
        files = {k: result[k] for k in ("path", "html_path", "html_duration", "html_size", "html_fps")}
        if span is not None:
            # A trim can arrive while a text revision is still rendering.
            # Keep the source bounds in sync with the newly baked hold.
            files["source_duration"] = result["source_duration"]
        return files

    def current():
        return jobs.get(key) is job and not editor.is_closed and editor.doc is doc

    def failed(exc):
        if current():
            jobs.pop(key)
            if not isinstance(exc, InterruptedError):
                editor.notify(str(exc))

    def done(files):
        if not current():
            return
        jobs.pop(key)
        renders = editor._title_movies
        renders[key] = files
        while len(renders) > 32:
            renders.popitem(last=False)
        if doc._gesture is None:
            # Only replace derived assets. The current document owns timing,
            # position, sound, history and selection, not the worker's copy.
            refresh_edits(editor)

    job = jobs[key] = Job(bake, done, failed, executor=title_pool)


def refresh_edits(editor):
    """Reconcile on the UI thread. A superseded worker can never publish here."""
    items = list(_pending(editor))
    if not items and not getattr(editor, "_title_edits", None):
        return
    if not hasattr(editor, "_title_edits"):
        editor._title_edits = {}
        editor._title_movies = OrderedDict()
    jobs = editor._title_edits
    renders = editor._title_movies
    needed = {}
    changed = False
    for item in items:
        key = _key(editor.doc.data, item)
        files = renders.get(key)
        if files and all(Path(files[k]).is_file() for k in ("path", "html_path")):
            _install(item, files)
            renders.move_to_end(key)
            changed = True
        else:
            needed.setdefault(key, item)
    for key in jobs.keys() - needed.keys():
        jobs.pop(key).cancel()
    for key, item in needed.items():
        if key not in jobs:
            _schedule(editor, key, item)
    if changed:
        editor.document_changed("更新标题缓存")
