"""Offline assistant actions and project deltas. No Qt objects enter a media job."""
from __future__ import annotations

from collections import defaultdict
import re

from .document import finish
from .theme import ink, tr


def message(zh, en):
    return en if ink.language == "en" else tr(zh)


def _count(zh, en, n):
    return message(zh, en).replace("%lld", str(n))


def _clock(t):
    m, s = divmod(max(int(t), 0), 60)
    return (f"{m // 60}:{m % 60:02}" if m >= 60 else str(m)) + f":{s:02}"


def changes(before, after):
    """Match AgentBridgeServer.changes. Separate the result card from assistant text."""
    out = []

    def add(label, value):
        out.append(dict(label=tr(label), value=value))

    def grouped(project):
        groups = defaultdict(list)
        for item in project.get("effects", ()):
            groups[item.get("type")].append(item)
        for k in ("camera_motion", "screen_effects"):
            groups[k].extend(project.get(k, ()))
        return groups

    left, right = grouped(before), grouped(after)
    a, b = left["subtitle"], right["subtitle"]
    if a != b:
        if len(a) == len(b):
            add("字幕", _count("修改 %lld 条", "Changed %lld", sum(x != y for x, y in zip(a, b))))
        else:
            value = message("%lld 条 → %lld 条", "%lld → %lld")
            add("字幕", value.replace("%lld", str(len(a)), 1).replace("%lld", str(len(b)), 1))
    adjusted = message("已调整", "Adjusted")
    if before.get("caption_style") != after.get("caption_style"):
        add("字幕样式", adjusted)
    for label, types in (
        ("动效", ("html", "motion", "animation")), ("音频", ("audio",)), ("视频", ("video",)),
        ("贴纸", ("image", "sticker", "text", "key", "shape")), ("柔化", ("blur", "spotlight")),
        ("缩放", ("zoom",)), ("3D 运镜", ("tilt",)), ("镜头动画", ("camera_motion", "camera")),
    ):
        old = {v["id"]: v for k in types for v in left[k]}
        new = {v["id"]: v for k in types for v in right[k]}
        added = [v for k, v in new.items() if k not in old]
        edited = sum(v != old[k] for k, v in new.items() if k in old)
        removed = len(old.keys() - new.keys())
        parts = []
        if len(added) == 1:
            item = added[0]
            parts.append(message("新增", "Added") + f" {_clock(item['start'])}–{_clock(finish(item))}")
        elif added:
            parts.append(_count("新增 %lld 段", "Added %lld", len(added)))
        if edited:
            parts.append(_count("调整 %lld 段", "Adjusted %lld", edited))
        if removed:
            parts.append(_count("删除 %lld 段", "Deleted %lld", removed))
        if parts:
            add(label, " · ".join(parts))
    if before.get("assets") != after.get("assets"):
        diff = len(after.get("assets", ())) - len(before.get("assets", ()))
        if diff > 0:
            add("素材", _count("导入 %lld 个", "Imported %lld", diff))
        elif diff < 0:
            add("素材", _count("移除 %lld 个", "Removed %lld", -diff))
    if before.get("clips") != after.get("clips"):
        add("剪辑", message("主轨道已修改", "Main track modified"))
    if before.get("markers") != after.get("markers"):
        previous = {v["id"] for v in before.get("markers", ())}
        count = sum(v["id"] not in previous for v in after.get("markers", ()))
        add("标记", _count("新增 %lld 个", "Added %lld", count) if count else adjusted)
    style, other = before.get("style", {}), after.get("style", {})
    if style != other or before.get("export_settings") != after.get("export_settings"):
        categories = set()
        for key in style.keys() | other.keys():
            if style.get(key) == other.get(key):
                continue
            if key.startswith("camera"):
                categories.add("摄像头")
            elif key.startswith(("volume", "audio", "mic", "system")):
                categories.add("音频")
            elif key.startswith(("cursor", "pointer", "click")):
                categories.add("光标")
            elif key.startswith(("motion", "zoom")):
                categories.add("运镜")
            else:
                categories.add("画布")
        if before.get("export_settings") != after.get("export_settings"):
            categories.add("导出")
        labels = [tr(k) for k in ("画布", "摄像头", "音频", "运镜", "光标", "导出") if k in categories]
        add("全片设置", message("、", ", ").join(labels) or adjusted)
    return out


def is_question(text):
    """Refuse to infer destructive edits from negated or informational requests."""
    return bool(re.search(
        r"不要|别(?:再|给我|把|动|剪|删|生成|添加)|不用|无需|禁止|如何|怎么|教程|[?？]$"
        r"|\b(?:do not|don['’]t|never|without|how (?:do|to|can)|explain)\b", text, re.I))


def speech_plan(text):
    explicit = re.search(r"(?:字幕|标题|标记|captions?|subtitles?|titles?|markers?)\s*[:：]", text, re.I)
    if explicit or is_question(text):
        return None
    text = text.casefold()
    if re.search(r"静音|停顿|无声|空白音|\b(?:silences?|silent (?:parts?|gaps?|sections?)|pauses?)\b", text):
        cut = re.search(r"删|去掉|去除|剪|移除|剔除|切掉|清除|\b(?:cut|remove|trim|delete|eliminate)\b", text)
        review = re.search(r"检测|预览|分析|找出|查找|查看|\b(?:inspect|analyse|analyze|find|detect|preview|show)\b", text)
        if not (cut or review):
            return None
        opts = {}
        time = re.search(r"(?:超过|大于|至少|长于|\blonger than\b|[>≥])\s*(\d+(?:\.\d+)?)\s*(毫秒|秒|ms|s(?:ec(?:ond)?s?)?)", text)
        if time:
            opts["minimum"] = float(time[1]) / (1000 if time[2] in ("毫秒", "ms") else 1)
        level = re.search(r"(-\d+(?:\.\d+)?)\s*db", text)
        if level:
            opts["threshold"] = float(level[1])
        return dict(speech="silences", tool="audio_analyze_edits", params=opts,
                    apply=bool(cut) and not re.search(r"仅|只|先预览|preview|only", text), edits=[], reply="")
    caps = re.search(r"字幕|转写|转录|语音识别|语音转文字|听写|转文字|文稿|\b(?:subtitles?|captions?|transcrib\w*|transcript\w*)\b", text)
    if not caps:
        return None
    if re.search(r"对齐|校准|同步|校正时间|\b(?:align|sync|synchroni[sz]e)\b", text):
        return dict(speech="align", tool="subtitles_align_to_speech", params={}, edits=[], reply="")
    if re.search(r"整理|清理|去口癖|去除语气词|\b(?:tidy|clean)\b", text):
        return dict(speech="tidy", tool="subtitles_update_text", params={}, edits=[], reply="")
    bilingual = re.search(r"双语|中英|中英文|中[、和/英-]英|英中|bilingual|dual.language|chinese[ –/&+-]+english|english[ –/&+-]+chinese", text)
    english = re.search(r"英文|英语|english", text)
    if not (bilingual or re.search(r"生成|自动|识别|听写|制作|转写|转录|转字幕|转文字|语音转|翻译|加上|提取|"
                                    r"\b(?:generate|transcrib\w*|translat\w*|create|automatic\w*|auto|recognize|extract|make)\b", text)):
        return None
    opts = dict(mode="bilingual" if bilingual else "english" if english else "original")
    for name, pattern in (
        ("microphone", r"麦克风|\bmic(?:rophone)?\b"),
        ("voiceover", r"旁白|配音|voice.?over"),
        ("system", r"系统(?:声|音)|system (?:sound|audio)"),
        ("mix", r"混音|混合音频|full mix"),
        ("recording", r"录制音频|录屏原声|recorded audio"),
    ):
        if re.search(pattern, text):
            opts["source"] = name
            break
    if re.search(r"重新(?:生成|识别|转写)|重新转录|regenerate|retranscribe", text):
        opts["refresh"] = True
    return dict(speech="transcribe", tool="audio_transcribe", params=opts, edits=[], reply="")


def speech_work(plan, project, cache_dir, settings, progress, cancel):
    """Worker entry point. It receives a detached render snapshot and returns a proposal."""
    from speech import local_action
    from speech.analysis import analyze

    kind, params = plan["speech"], plan["params"]
    result = dict(plan)
    if kind == "silences":
        cuts = local_action(project, cache_dir, settings, kind, params, progress, cancel)
        result["count"] = len(cuts)
        if cuts and plan["apply"]:
            result["edits"] = [dict(op="cut_ranges", ranges=[dict(start=a, end=b) for a, b in cuts])]
        else:
            result["cuts"] = cuts
        return result
    if kind == "transcribe":
        cues = local_action(project, cache_dir, settings, kind, params, progress, cancel)
    elif kind == "align":
        progress(0.)
        cues = analyze(project, cache_dir, settings, plan["tool"], params, cancel=cancel)["cues"]
        progress(1.)
    elif kind == "tidy":
        from .captions import clean_text

        cues = []
        for e in project["effects"]:
            if e["type"] == "subtitle":
                primary = clean_text(e["text"]) or e["text"]
                cues.append(dict(id=e["id"], text=primary, second=clean_text(e.get("second", "")),
                                 start=e["start"], duration=e["duration"]))
        progress(1.)
    else:
        raise ValueError("未知语音操作。")
    result["count"] = len(cues)
    if cues:
        result["edits"] = [dict(op="subtitles_set", cues=cues)]
    return result



TOOL_STEPS = {
    "project_summary": ("project.summary", "正在读取项目信息", "Reading project information"),
    "audio_transcribe": ("audio.transcribe", "正在转写音频", "Transcribing audio"),
    "audio_analyze_edits": ("audio.analyzeEdits", "正在分析语音与停顿", "Analyzing speech and pauses"),
    "subtitles_set": ("subtitles.set", "正在写入字幕", "Writing subtitles"),
    "subtitles_align_to_speech": ("subtitles.alignToSpeech", "正在对齐字幕", "Aligning subtitles"),
    "subtitles_update_text": ("subtitles.updateText", "正在写入字幕", "Writing subtitles"),
    "subtitles_style": ("subtitles.style", "正在调整设置", "Adjusting settings"),
    "timeline_insert_black": ("timeline.insertBlack", "正在插入黑场", "Inserting a black clip"),
    "timeline_cut": ("timeline.cut", "正在剪辑", "Editing"),
    "timeline_update": ("timeline.update", "正在剪辑", "Editing"),
    "timeline_remove": ("timeline.remove", "正在删除片段", "Removing clips"),
    "settings_set": ("settings.set", "正在调整设置", "Adjusting settings"),
    "marker_add": ("marker.add", "正在添加时间线标记", "Adding a marker"),
    "motion3d_add": ("motion3d.add", "正在添加 3D 运镜", "Adding a 3D move"),
    "highlight_add": ("highlight.add", "正在添加画面标注", "Adding a highlight"),
    "zoom_add": ("zoom.add", "正在添加缩放", "Adding a zoom"),
    "sticker_list": ("sticker.list", "正在查看贴图库", "Browsing stickers"),
    "title_list": ("title.list", "正在查看标题", "Browsing titles"),
    "title_read": ("title.read", "正在读取标题", "Reading title"),
    "title_create": ("title.create", "正在制作标题", "Creating title"),
    "title_place": ("title.place", "正在放置标题", "Placing title"),
    "video_export": ("video.export", "正在导出视频", "Exporting video"),
    "video_export_status": ("video.exportStatus", "正在查看导出进度", "Checking export"),
    "video_export_cancel": ("video.exportCancel", "正在取消导出", "Cancelling export"),
    "timeline_add_sticker": ("timeline.addSticker", "正在放置素材", "Placing media"),
}


def operation_tool(op):
    if op.get("op") == "add":
        return {"marker": "marker_add", "zoom": "zoom_add", "subtitle": "subtitles_set",
                "tilt": "motion3d_add", "blur": "highlight_add",
                "spotlight": "highlight_add"}.get(op.get("type"), "timeline_add_sticker")
    return {"cut": "timeline_cut", "cut_ranges": "timeline_cut", "black": "timeline_insert_black",
            "subtitles_set": "subtitles_set", "subtitle_style": "subtitles_style",
            "style": "settings_set", "remove": "timeline_remove"}.get(op.get("op"), "timeline_update")


def completed_step(step, count, delta):
    if step == "subtitles_set":
        return _count("写入了 %lld 条字幕", "Wrote %lld subtitles", count)
    if step == "subtitles_align_to_speech":
        return message("把字幕对齐到了语音", "Aligned subtitles to speech")
    if step == "subtitles_update_text":
        return message("AI 修改字幕文字", "Updated subtitle text")
    if step == "timeline_cut":
        return _count("剪掉了 %lld 处", "Cut %lld sections", count)
    return " · ".join(f"{e['label']} {e['value']}" for e in delta) or message("已完成", "Done")
