"""MCP adapter for an explicitly enabled editor. No listener is opened by default."""

from __future__ import annotations
from copy import deepcopy
import json
from pathlib import Path

from PySide6.QtCore import QEventLoop
from PySide6.QtWidgets import QApplication

from .document import Document, finish, layout, project_for_render
from .jobs import Job, fingerprint
from .storage import files_in


CATALOG = {
    entry["name"]: entry for entry in json.loads(Path(__file__).with_name("catalog.json").read_text("utf8"))
}
DESCRIPTIONS = {
    "audio_transcribe": "Transcribe the local mix with faster-whisper. Returns timed words, caption hints and analysisId.",
    "app_help": "Read the bundled DogSC guide for usage, speech edits, subtitles or motion.",
    "project_summary": "Timeline, geometry, recordings, markers, subtitles and authored visuals in output seconds.",
    "template_read": "List local motion templates, or inspect an existing project HTML motion by path.",
    "timeline_inspect": "Read editable values and timing of selected objects, including main-clip source times.",
    "media_list": "List the open project assets. Optionally filter by kind.",
    "canvas_snapshot": "Save a PNG of a source or composited canvas at the requested time. The playhead stays in place.",
    "canvas_review": "Check two to nine source frames on a numbered PNG contact sheet.",
    "settings_get": "Read whole-project picture, camera, sound, pointer and opening styles.",
    "settings_set": "Apply a validated subset of settings_get as an undoable patch.",
    "timeline_get": "Read editable clips, effects and markers in output time, together with a revision for writes.",
    "sound_download": "Import a CC0 sound effect with an HTTPS source page, direct file and Creative Commons Zero license URL.",
}
for name, value in DESCRIPTIONS.items():
    CATALOG[name]["description"] = value


def tools_for(codex=False):
    if not codex:
        return list(CATALOG.values())
    tools = deepcopy([v for k, v in CATALOG.items() if k != "sound_create"])
    create = next(m for m in tools if m["name"] == "html_create")
    create["inputSchema"]["properties"].pop("sound", None)
    return tools


SPEECH = {
    "audio_analyze_edits",
    "audio_transcribe",
    "audio_preview_cuts",
    "subtitles_set_from_words",
    "subtitles_align_to_speech",
}
VISUAL = {"canvas_snapshot", "canvas_review", "pointer_events", "audio_export"}
ASSETS = {
    "media_import",
    "timeline_add_audio",
    "timeline_add_video",
    "timeline_add_sticker",
    "sound_create",
    "html_create",
    "html_update",
    "image_download",
    "sound_download",
}
READ = {
    "title_list", "title_read", "sticker_list", "video_export", "video_export_status", "video_export_cancel",
    "project_summary",
    "media_list",
    "timeline_get",
    "timeline_inspect",
    "subtitles_get",
    "settings_get",
    "app_help",
    "template_read",
    "html_preview",
    "audio_analyze_edits",
    "audio_transcribe",
    "audio_preview_cuts",
} | VISUAL


def revision(doc):
    return fingerprint(doc.data)


def _read(editor, doc, name, params):
    from .assistant import snapshot
    from .media import kind
    from .bridge_edit import describe, settings

    data = snapshot(doc)
    data["revision"] = revision(doc)
    for group in ("clips", "effects", "markers"):
        for item in data[group]:
            item["end"] = finish(item)
            if "second" in item:
                item["secondary"] = item["second"]
            if group == "markers":
                item["name"] = item.get("text", "")
                item["hasNote"] = bool(item["name"] and not item["name"].startswith("标记 "))
    if name == "timeline_get":
        data["segments"] = data["clips"]
        data["zooms"] = [e for e in data["effects"] if e["type"] == "zoom"]
        data["cameraMotionClips"] = [describe(e) for e in doc.data.get("camera_motion", ())]
        data["screenEffectClips"] = [describe(e) for e in doc.data.get("screen_effects", ())]
        return data
    if name == "project_summary":
        includes = [item for item in data["effects"] if item["type"] == "motion"]
        result = {k: v for k, v in data.items() if k not in ("clips", "effects")}
        result.update(
            clip_count=len(data["clips"]),
            effect_count=len(data["effects"]),
            motions=includes,
            subtitleCount=sum(e["type"] == "subtitle" for e in data["effects"]),
        )
        if params.get("reviewMotions"):
            result["motionReview"] = {
                "count": len(includes),
                "fullFrame": sum(i.get("w", 1) >= 0.98 for i in includes),
                "lowerHalf": sum(i.get("y", 0.5) > 0.5 for i in includes),
            }
        return result
    if name == "timeline_inspect":
        ids = params.get("ids") or ([params["id"]] if "id" in params else None)
        if ids and (not isinstance(ids, list) or any(doc.lookup(k) is None for k in ids)):
            raise ValueError("目标片段不存在。")
        items = [describe(obj) for obj in doc.items(auxiliary=True) if not ids or obj["id"] in ids]
        return {"revision": data["revision"], "objects": items}
    if name == "subtitles_get":
        cues = [e for e in data["effects"] if e["type"] == "subtitle"]
        review = [
            dict(id=a["id"], overlap=a["end"] - b["start"])
            for a, b in zip(cues, cues[1:])
            if a["end"] > b["start"] + 0.001
        ]
        return dict(cues=cues, revision=data["revision"], segmentationReview=review)
    if name == "settings_get":
        return settings(doc)
    if name == "media_list":
        rows = []
        for path in dict.fromkeys(files_in(doc.data)):
            asset = Path(path)
            media_type = "animation" if asset.suffix.lower() in (".html", ".htm", ".dmhtml") else kind(path)
            if (
                asset.suffix.lower() == ".jsonl"
                or not media_type
                or media_type == "unknown"
                or (params.get("kind") and params["kind"] != media_type)
            ):
                continue
            rows.append(
                dict(
                    assetId=fingerprint(str(asset).casefold())[:24],
                    kind=media_type,
                    name=asset.name,
                    path=str(asset),
                    missing=not asset.is_file(),
                )
            )
        return dict(scope="project", assets=rows)
    if name == "app_help":
        guides = {
            "口播剪辑": "Skill-SpeechCut",
            "字幕": "Skill-Subtitles",
            "动效包装": "Skill-MotionPackaging",
            "动效与包装": "Skill-MotionPackaging",
            "音效": "Skill-MotionPackaging",
            "使用说明": "DogSC-Guide",
        }
        topic = params.get("topic", "使用说明")
        path = editor.resources / "Agent" / (guides.get(topic, "DogSC-Skill") + ".md")
        return {"topic": topic, "content": path.read_text("utf8").replace("原创配乐", "配乐")}
    raise ValueError(name)


def background(editor, fn, progress=None):
    """Dispatch decoding to the same bounded worker pool used by the editor."""
    if editor._mcp_job:
        raise ValueError("操作进行中。")
    loop = QEventLoop()
    result = []

    def done(value, exc):
        result.append((value, exc))
        loop.quit()

    job = Job(fn, lambda v: done(v, None), lambda e: done(None, e), progress)
    editor._mcp_job = job
    try:
        loop.exec()
        if not result or editor.is_closed:
            job.cancel()
            raise InterruptedError("项目已关闭。")
        value, exc = result[0]
        if exc:
            raise exc
        return value
    finally:
        editor._mcp_job = None


def call(editor, name, params, *, preparation=None, guard=None, cancelled=None, replacing=None, thread=None,
         activity=None):
    """Keep mutable assets stable while an export consumes its project snapshot."""
    if name not in CATALOG or not isinstance(params, dict):
        raise ValueError("未知工具或无效参数。")
    writes = name not in READ
    if writes and getattr(getattr(editor, "_export_dialog", None), "task", None):
        raise ValueError("Video export in progress. Wait for completion before modifying the project or its assets.")
    if name == "video_export" and getattr(editor, "_agent_writes", 0):
        raise ValueError("The editor is busy. Wait for the current edit to finish.")
    if writes:
        editor._agent_writes = getattr(editor, "_agent_writes", 0) + 1
    try:
        return _call(editor, name, params, preparation=preparation, guard=guard, cancelled=cancelled,
                     replacing=replacing, thread=thread, activity=activity)
    finally:
        if writes:
            editor._agent_writes -= 1


def _call(editor, name, params, *, preparation, guard, cancelled, replacing, thread, activity):
    from .assistant import confirm
    from .bridge_edit import edit

    if editor.is_closed or editor._closing or editor._manual_save:
        raise RuntimeError("项目已关闭或正在保存。")
    doc = editor.doc
    start_revision = revision(doc)
    if params.get("revision") is not None and str(params["revision"]) != start_revision:
        raise ValueError("工程已修改，请重新读取时间线。")

    def current():
        if guard:
            guard()
        if (editor.is_closed or editor._closing or editor._manual_save or editor.doc is not doc
                or start_revision != revision(editor.doc)):
            raise ValueError("项目已变化。")

    def run(fn):
        def work(report, cancel):
            return fn(report, lambda: cancel() or (cancelled is not None and cancelled()))
        value = background(editor, work, activity.progress if activity else None)
        current()
        return value

    if guard:
        guard()
    write = name not in READ
    if write or name == "audio_export" and params.get("path"):
        if QApplication.activeModalWidget() or doc._gesture:
            raise ValueError("请先处理当前对话框。")
        review = json.dumps(params, ensure_ascii=False, indent=2)
        if not confirm(editor, "应用剪辑", "MCP · " + name + "\n\n" + review, "应用"):
            return {"applied": False, "revision": start_revision}
        current()
    if name=="sticker_list":
        from .ink_library import sticker_list
        return sticker_list(params.get("query"))
    if name in ("title_list","title_read","title_create","title_place"):
        from .title_scenes import title_command
        result=title_command(editor,name,params)
        if name=="title_place" and isinstance(result,dict):
            result.update(applied=True,revision=revision(doc))
        return result
    if name in ("video_export","video_export_status","video_export_cancel"):
        if name=="video_export" and params.get("revision") != start_revision:
            raise ValueError("Use a fresh revision from timeline_get before exporting.")
        from .agent_export import perform
        return perform(editor, name, params, thread=thread, cancelled=cancelled)
    if name in READ - (SPEECH | VISUAL | {"template_read", "html_preview"}):
        return _read(editor, doc, name, params)
    copy = Document(deepcopy(doc.data))
    copy.position, copy.selection = doc.position, doc.selection[:]
    resources, cache = editor.resources, editor.cache_dir
    project = project_for_render(copy.data)
    if name == "html_create" and "speechAnchor" in params:
        from speech.analysis import analyze

        anchor = params["speechAnchor"]
        settings = {k: editor.settings.value(k) for k in editor.settings.allKeys() if k.startswith("speech/")}
        request = dict(analysisId=anchor["analysisId"], fromWord=anchor["word"])
        speech = run(lambda p, c: analyze(project, cache, settings, "audio_transcribe", request,
                                          cancel=c, preparation=preparation))
        point = speech["words"][0]
        local = float(anchor.get("localTime", 0))
        params = params | dict(start=point.get("captionStart", point["s"]) - local)
    if name == "audio_export":
        from .bridge_review import export_audio
        return export_audio(editor, project, params, thread, start_revision, run)
    if name in VISUAL:
        from .bridge_review import review

        return run(lambda p, c: review(project, name, params, cache, p, c))
    if name == "timeline_add_sticker" and "stickerID" in params:
        from .ink_library import tool_sticker
        spec=tool_sticker(copy, params)
        item=copy.add_effect("image",spec["start"],spec["duration"],
                             **{k:v for k,v in spec.items() if k not in ("type","start","duration")})
        result=dict(id=item["id"],start=item["start"],end=item["start"]+item["duration"],
                    stickerID=params["stickerID"])
    elif name in ASSETS or name in ("template_read", "html_preview"):
        from .bridge_media import media_action

        result = run(lambda p, c: media_action(copy, name, params, resources, cache, p, c))
        if not write:
            return result
    elif name in SPEECH or (
        name == "timeline_cut"
        and any(k in params for k in ("analysisId", "wordRanges", "pauses", "pauseGroups", "tightenPausesIn"))
    ):
        from speech.analysis import analyze

        prefs = {
            key: editor.settings.value(key) for key in editor.settings.allKeys() if key.startswith("speech/")
        }
        result = run(lambda p, c: analyze(project, cache, prefs, name, params, cancel=c,
                                         preparation=preparation))
        if not write:
            return result
        current()
        action = "timeline_cut" if name == "timeline_cut" else "subtitles_set"
        result.update(edit(copy, action, result))
    else:
        result = edit(copy, name, params)
    current()
    layout(copy.data)
    editor.monitor.pause()
    with doc.edit("AI 剪辑", replacing=replacing):
        doc.data = copy.data
        doc.selection = copy.selection
        doc.position = copy.position
    editor.monitor.seek(doc.position)
    editor.changed_selection()
    if editor.library.media is not None:
        editor.library._populate()
    return dict(result, applied=True, revision=revision(doc), duration=doc.duration)
