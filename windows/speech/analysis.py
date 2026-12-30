"""Timeline-aware local analysis. All output times are edited-project seconds."""
from __future__ import annotations

from bisect import bisect_right
from collections import OrderedDict
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
import math
import hashlib
import json
from pathlib import Path
import re
import tempfile
from threading import Event, Lock
import unicodedata
import wave

import numpy as np

from .local import Cancelled, SpeechError, recognize, local_models, model_name, python_path, translation_model
from ._evidence import Evidence, check, flag, number
from ._transcript import Transcript, from_words, align_existing
from ._edits import resolve, exact_ranges


_recognition_cache = OrderedDict()
_cache_lock = Lock()


def _recognize_cached(path, options, notify, cancel):
    # Reuse only the same edited PCM with the same offline model and language.
    # Never write recognized speech into a persistent shared cache.
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while block := source.read(1024 * 1024):
            if cancel():
                raise Cancelled()
            digest.update(block)
    model = Path(options["model"]) / "model.bin"
    try:
        stamp = model.stat().st_mtime_ns
    except OSError as exc:
        raise SpeechError("找不到本地模型文件 model.bin。") from exc
    key = (digest.digest(), stamp, *(options.get(k) for k in
           ("python", "model", "language", "device", "mode", "prompt", "vad")))
    if options.get("reuse", True):
        with _cache_lock:
            if key in _recognition_cache:
                _recognition_cache.move_to_end(key)
                return _recognition_cache[key]
    result = recognize(path, options, notify, cancel)
    if not cancel():
        with _cache_lock:
            _recognition_cache[key] = result
            while len(_recognition_cache) > 3:
                _recognition_cache.popitem(last=False)
    return result


def source_project(project: dict, source: str) -> dict:
    """Choose the dialogue, programme, system, voiceover or microphone signal."""
    if source == "mix":
        return project
    selected = deepcopy(project)
    selected["effects"] = [
        item for item in selected.get("effects", [])
        if item.get("type") == "audio" and item.get("audio_kind", item.get("kind")) == "voiceover"
        and source in ("dialogue", "voiceover", "recording")
    ]
    style = selected["style"] = dict(selected.get("style") or {}, motion_sounds=False,
                                      click_sounds=False, typing_sounds=False)
    for clip in selected.get("clips", []):
        local = dict(clip.get("style") or {})
        mic = (clip.get("microphone") and not local.get("mic_muted", style.get("mic_muted"))
               and float(local.get("mic_volume", style.get("mic_volume",1)))>0)
        if source in ("microphone", "voiceover") or source == "dialogue" and mic:
            local["system_muted"] = True
        if source in ("system", "voiceover"):
            local["mic_muted"] = True
        local["camera_volume"] = 0.
        clip["style"] = local
    return selected


@contextmanager
def mix_file(project, cache_dir, source, cancel):
    from engine import build_audio
    if float(project.get("duration", 0)) <= 0.:
        raise SpeechError("请先把素材添加到主轨。")
    if cancel():
        raise Cancelled()
    work = Path(cache_dir) / "speech"
    work.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(prefix="mix-", dir=work) as folder:
        path = Path(folder)/"programme.wav"
        build_audio(source_project(project, source), path, cancel=cancel)
        if cancel():
            raise Cancelled()
        yield path


@dataclass(frozen=True)
class Quiet:
    start: float
    end: float
    db: float
    peak: float

    @property
    def duration(self):
        return self.end - self.start


def quiet_regions(path: Path, *, threshold=-44., minimum=.50, padding=.08,
                  cancel=lambda: False, progress=lambda pos: None) -> list[Quiet]:
    """Streaming 10 ms, channel-aware RMS plus a short transient guard.

    No entire audio file is loaded into RAM. A transient stops the candidate
    even if its surrounding silence would put the full-window RMS below gate.
    """
    candidates = []
    have_voice = False
    threshold, minimum, padding = float(threshold), float(minimum), float(padding)
    if not -90 <= threshold < 0 or minimum <= 0 or padding < 0:
        raise SpeechError("请检查静音阈值、最短时长和保留时间。")
    with wave.open(str(path), "rb") as wav:
        rate, channels = wav.getframerate(), wav.getnchannels()
        if wav.getsampwidth() != 2 or rate < 8000 or channels < 1:
            raise SpeechError("分析需要 16 位 PCM 音频。")
        total = wav.getnframes()
        unit = round(rate / 100)
        window = unit * 400
        count = 0
        start = None
        sum_sq = max_peak = 0.
        gate = 10. ** (threshold / 20)
        guard = min(1., gate * 5.)
        def finish(end):
            nonlocal start, sum_sq, max_peak
            if start is None:
                return
            n = end - start
            if n >= round(minimum * rate):
                first = start / rate + (padding if start else 0)
                last = end / rate - (padding if end < total else 0)
                if last - first >= .04:
                    db = 10 * math.log10(max(1e-12, sum_sq / max(n, 1)))
                    peak = 20 * math.log10(max(1e-6, max_peak))
                    candidates.append(Quiet(first, last, db, peak))
            start = None
            sum_sq = max_peak = 0.
        while count < total:
            if cancel():
                raise Cancelled()
            raw = wav.readframes(window)
            if not raw:
                break
            samples = np.frombuffer(raw, "<i2").astype(np.float32).reshape(-1, channels) / 32768.
            n = len(samples)
            tail = (-n) % unit
            if tail:
                samples = np.pad(samples, ((0,tail),(0,0)))
            blocks = samples.reshape(-1, unit, channels)
            energy = (blocks * blocks).sum(axis=1).max(axis=1)
            peaks = np.abs(blocks).max(axis=(1,2))
            for i, (power, peak) in enumerate(zip(energy, peaks)):
                left = count + i*unit
                size = min(unit, total - left)
                if power <= gate*gate*size and peak < guard:
                    if start is None:
                        start = left
                    sum_sq += float(power)
                    max_peak = max(max_peak, float(peak))
                else:
                    have_voice = True
                    finish(left)
            count += n
            progress(count / max(1, total))
        finish(count)
    if not have_voice:
        raise SpeechError("这条音轨没有高于阈值的声音。请选其他音轨或降低阈值。")
    return candidates


def _width(text):
    return sum(2 if unicodedata.east_asian_width(c) in ("W","F") else 1 for c in text)


def _words(segment):
    """Retain the token spacing supplied by Whisper for CJK and Latin text."""
    words = [w for w in segment.get("words") or () if w[2]]
    if words:
        return words
    return [[segment["start"], segment["end"], segment["text"]]]


_END = re.compile(r"[。！？!?…\.]+[”’»)\]]*$")
_PAUSE = re.compile(r"[，；：,;:。！？!?…\.]+[”’»)\]]*$")


def make_cues(segments, duration: float, max_units=46) -> list[dict]:
    """Split on measured word boundaries, keeping punctuation with its word."""
    output: list[dict] = []
    for segment in segments:
        words = _words(segment)
        while words:
            n = 0
            text = ""
            last_pause = 0
            for a, b, token in words:
                joined = text + token
                if n and token.strip() and (
                        _width(joined.strip()) > max_units or b - words[0][0] > 6.
                        or a - words[n - 1][1] > .65):
                    if last_pause and last_pause >= n * .45:
                        n = last_pause
                    break
                n += 1
                text = joined
                if _PAUSE.search(text.strip()):
                    last_pause = n
                if _END.search(text.strip()) and b - words[0][0] >= .55:
                    break
            use, words = words[:max(1,n)], words[max(1,n):]
            text = "".join(w[2] for w in use).strip()
            if not text:
                continue
            start = max(0., float(use[0][0]))
            end = min(duration, max(start + .065, float(use[-1][1])))
            if not (math.isfinite(start) and math.isfinite(end)) or start >= duration:
                continue
            if output:
                previous = output[-1]
                prev_end = previous["start"] + previous["duration"]
                if start < prev_end:
                    if start > previous["start"] + .075:
                        previous["duration"] = start - previous["start"]
                    else:
                        start = prev_end
                if end <= start or re.fullmatch(r"[\s，。；！？!?,.;:…]+", text):
                    previous["text"] += text
                    previous["duration"] = max(previous["duration"], end-previous["start"])
                    continue
            if end > start:
                output.append(dict(type="subtitle", start=start, duration=end-start, text=text, second=""))
    return output


def align_second(cues, secondary):
    """Assign a translation exactly once to the best overlapping timed cue."""
    if not cues:
        return
    starts = [c["start"] for c in cues]
    for a, b, token in secondary:
        if not token or b < starts[0] - .2:
            continue
        first = max(0, bisect_right(starts,a)-1)
        best, match = None, -1.
        for idx in range(first, len(cues)):
            cue = cues[idx]
            if cue["start"] > b + .2:
                break
            overlap = min(b, cue["start"] + cue["duration"]) - max(a, cue["start"])
            if overlap >= -.2 and overlap > match:
                match, best = overlap, idx
        if best is not None:
            cues[best]["second"] += token
    for cue in cues:
        cue["second"] = cue["second"].strip()


def _usable_english(source, target):
    if not target.strip():
        return False
    chars = re.sub(r"[\d\s\W_]", "", target)
    english = re.findall(r"[A-Za-z]", chars)
    return len(english) >= max(2, len(chars)*.6) and source.casefold().strip() != target.casefold().strip()


def transcription(project, cache_dir, options, progress, cancel):
    total = float(project["duration"])
    progress(.02, "mix")
    with mix_file(project, cache_dir, options["source"], cancel) as path:
        active = options.get("mode", "original")
        def notify(info):
            event, task = info.get("event"), info.get("task")
            if event == "loading":
                progress(.06, info["device"])
            elif event == "retry":
                progress(.04,"fallback")
            elif event in ("begin","info","segment"):
                ratio = min(1., float(info.get("end",0)) / max(.001,total))
                if active == "bilingual":
                    ratio = ratio*.5 + (.5 if task=="translate" else 0.)
                progress(.08 + ratio*.90, task)

        result = _recognize_cached(path, options, notify, cancel)
    if cancel():
        raise Cancelled()
    raw = result["translate"] if active == "english" else result["transcribe"]
    cues = make_cues(raw, total, options.get("max_units",46))
    if not cues:
        raise SpeechError("未识别出可用语音。可改选音轨、指定语言或关闭语音活动检测后重试。")
    notice = ""
    if active == "bilingual":
        original = "".join(s["text"] for s in result["transcribe"])
        translation = "".join(s["text"] for s in result["translate"])
        if result["language"] == "en" and not result["translate"]:
            notice = "english_source"
        elif _usable_english(original, translation):
            align_second(cues, [w for seg in result["translate"] for w in _words(seg)])
        else:
            notice = "no_translation"
    if active == "english" and result["language"] != "en" and not _usable_english(
            "", "".join(c["text"] for c in cues)):
        raise SpeechError("当前模型未生成英文译文。可改用支持翻译的多语种 Whisper 模型。")
    if options.get("secondary"):
        from studio.subtitles import read_srt
        rows = read_srt(options["secondary"], total)
        align_second(cues, [(r["start"],r["start"]+r["duration"], r["text"]+" ") for r in rows])
    return dict(cues=cues, notice=notice, device=result["device"], language=result["language"])


_ANALYZE_TOOLS = {"audio_transcribe", "audio_analyze_edits", "audio_preview_cuts",
                  "timeline_cut", "subtitles_set_from_words", "subtitles_align_to_speech"}
_analysis_cache = OrderedDict()
_analysis_lock = Lock()
_AUDIO_FIELDS = ("id","start","duration","path","in","speed","volume","muted","hidden",
                 "microphone","system_audio","offsets","fade_in","fade_out")
_AUDIO_STYLE = ("volume","system_volume","mic_volume","system_muted","mic_muted","match_loudness")


def _audio_key(project,mode):
    """Compare audio edit decisions and source versions, ignoring scene-only edits."""
    signal = source_project(project,"dialogue" if mode=="narration" else "recording")
    files = set()
    def describe(item):
        d = {k:item[k] for k in _AUDIO_FIELDS if k in item}
        d["style"] = {k:v for k,v in (item.get("style") or {}).items() if k in _AUDIO_STYLE}
        for key in ("path","system_audio","microphone"):
            if item.get(key):
                files.add(str(item[key]))
        return d
    graph = dict(id=project.get("id"),duration=signal["duration"],mode=mode,
                 clips=[describe(c) for c in signal.get("clips",())],
                 voices=[describe(e) for e in signal.get("effects",())],
                 style={k:v for k,v in signal["style"].items() if k in _AUDIO_STYLE})
    versions={}
    for path in files:
        try:
            meta=Path(path).stat()
            versions[path]=(meta.st_ino,meta.st_mtime_ns,meta.st_size)
        except OSError:
            versions[path]=None
    graph["media"]=versions
    return hashlib.sha256(json.dumps(graph,sort_keys=True,default=str,allow_nan=False).encode()).digest()


def _preference(settings,key,default=None):
    return settings.get(key,settings.get("speech/"+key,default))


def _as_bool(value):
    return value not in (False,0,None,"","false","False","0")


def _language(value):
    if not isinstance(value,str) or not re.fullmatch(r"[a-zA-Z]{2,5}(?:[-_][a-zA-Z0-9]{2,8})*",value):
        raise SpeechError("language 需要有效的语言代码。")
    return re.split("[-_]",value.lower())[0]


def _model_settings(settings,language,refresh,mode="original"):
    # Interpreter/model choices come exclusively from the editor's settings.
    model = _preference(settings,"model")
    if not model:
        available = local_models()
        if mode in ("english", "bilingual"):
            model = translation_model(available)
        else:
            model = next((m for m in available if "large-v3" in model_name(m).lower()), None)
        model = model or next(iter(available), None)
    elif Path(model).parent.name == "models" and not Path(model).is_dir():
        # A portable installation may have been moved between launches.
        model = next((p for p in local_models() if model_name(p)==model_name(Path(model))), model)
    executable = _preference(settings,"python") or python_path()
    if not model or not executable:
        raise SpeechError("请先选择本地 faster-whisper 解释器和模型。")
    return dict(python=str(executable),model=str(model),mode=mode,language=language,
                device=_preference(settings,"device","auto") or "auto",
                vad=_as_bool(_preference(settings,"vad",True)),
                reuse=not refresh and _as_bool(_preference(settings,"reuse",True)))


def local_action(project, cache_dir, settings_dict, command, params=None,
                 progress=None, cancel=lambda: False):
    """Run a local assistant job. The editor owns progress and edit confirmation."""
    if params is None:
        params = {}
    if command not in ("transcribe", "silences") or not isinstance(params, dict):
        raise SpeechError("未知语音操作或参数无效。")
    settings = settings_dict or {}
    reported = -1.

    def report(value, *_):
        nonlocal reported
        if cancel():
            raise Cancelled()
        if progress and value > reported:
            reported = min(float(value), 1.)
            progress(reported)

    report(0.)
    transcribing = command == "transcribe"
    source = params.get("source", params.get("speechInput", _preference(
        settings, "source" if transcribing else "quiet_source",
        "dialogue" if transcribing else "mix")))
    if source == "narration":
        source = "dialogue"
    if source not in ("dialogue", "recording", "microphone", "voiceover", "system", "mix"):
        raise SpeechError("音频来源无效。")
    if transcribing:
        mode = params.get("mode", "original")
        if mode not in ("original", "english", "bilingual"):
            raise SpeechError("字幕模式无效。")
        language = _language(params.get("language", _preference(settings, "language", "auto")) or "auto")
        options = _model_settings(settings, language, flag(params, "refresh"), mode)
        options.update(source=source, max_units=2 * max(6, min(80, int(_preference(
            settings, "line_units", 23)))), prompt=str(params.get("prompt", ""))[:2000])
        while not _analysis_lock.acquire(timeout=.1):
            check(cancel)
        try:
            check(cancel)
            output = transcription(project, cache_dir, options, report, cancel)
        finally:
            _analysis_lock.release()
        if output.get("notice") == "no_translation":
            raise SpeechError("当前模型未生成英文译文。可改用支持翻译的多语种 Whisper 模型。")
        result = output["cues"]
    else:
        try:
            values = {key: float(params.get(key, _preference(settings, key, default)))
                      for key, default in (("threshold", -44.), ("minimum", .5), ("padding", .08))}
        except (TypeError, ValueError, OverflowError) as exc:
            raise SpeechError("请检查静音阈值、最短时长和保留时间。") from exc
        if (not all(math.isfinite(value) for value in values.values()) or
                not -90 <= values["threshold"] < 0 or values["padding"] < 0 or
                values["minimum"] <= 2 * values["padding"]):
            raise SpeechError("请检查静音阈值、最短时长和保留时间。")
        report(.05)
        with mix_file(project, cache_dir, source, cancel) as path:
            quiet = quiet_regions(path, **values, cancel=cancel, progress=lambda p: report(.25 + .75*p))
        result = [(item.start, item.end) for item in quiet]
    report(1.)
    return result


def cached_words(project, cache_dir, start, end):
    """Read only a matching transcript, never block the editor on an ASR job."""
    if not _analysis_lock.acquire(blocking=False):
        return []
    try:
        slot = str(Path(cache_dir).absolute()), str(project.get("id", ""))
        previous = _analysis_cache.get(slot)
        if previous is None:
            return []
        key, transcript = previous
    finally:
        _analysis_lock.release()
    if key[0] != _audio_key(project, transcript.source):
        return []
    limit = bisect_right(transcript.starts, end + .05)
    return [dict(start=w["s"], end=w["e"], text=w["t"]) for w in transcript.words[:limit]
            if w["e"] > start - .05 and w["s"] < end + .05]


class ShortcutPreparation:
    """One CLI turn's optional local transcription, private until a matching tool asks."""
    def __init__(self, executor, project, cache_dir, settings, cancelled=lambda:False):
        self.stop = Event()
        self.cancelled = lambda: self.stop.is_set() or cancelled()
        self.context = None
        self.future = executor.submit(self._prepare, project, cache_dir, dict(settings))

    def cancel(self):
        self.stop.set()
        self.future.cancel()

    @staticmethod
    def _context(key, options):
        model = Path(options["model"]) / "model.bin"
        stat = model.stat()
        return key, tuple(sorted(options.items())), stat.st_size, stat.st_mtime_ns

    def _prepare(self, project, cache_dir, settings):
        # Never displace an in-flight request. The caller owns a render snapshot.
        if self.cancelled() or not _analysis_lock.acquire(blocking=False):
            return None
        try:
            slot = str(Path(cache_dir).absolute()), str(project.get("id",""))
            previous = _analysis_cache.get(slot)
        finally:
            _analysis_lock.release()
        language = _language(_preference(settings, "language", "auto") or "auto")
        key = _audio_key(project, "narration"), language
        if previous and previous[0] == key:
            return None
        options = _model_settings(settings, language, False)
        if not options["reuse"]:
            return None
        self.context = self._context(key, options)
        with mix_file(project, cache_dir, "dialogue", self.cancelled) as path:
            audio = Evidence(path, project, self.cancelled)
            check(self.cancelled)
            # This turn has not claimed the result. Do not publish a cache entry.
            recognition = recognize(path, options, lambda _:None, self.cancelled)
        check(self.cancelled)
        if self.context != self._context((_audio_key(project, "narration"), language), options):
            return None
        return Transcript(audio, recognition, "narration", language, self.cancelled)

    def claim(self, key, options, cancel):
        import concurrent.futures
        try:
            context = self._context(key, options)
        except OSError:
            self.cancel()
            return None
        while not self.cancelled():
            check(cancel)
            if self.context is not None and self.context != context:
                self.cancel()
                return None
            try:
                value = self.future.result(timeout=.08)
            except concurrent.futures.TimeoutError:
                if not self.future.done():
                    continue
                return None
            except Exception:
                # Unavailable models or failed preparation must not prevent a
                # real request from trying again on its normal path.
                return None
            check(cancel)
            if self.context == context and not self.cancelled():
                return value
            return None
        return None


def _snapshot(project,cache_dir,settings,name,params,cancel,preparation=None):
    # Serialize model loads. A waiting caller may still cancel without waiting
    # for the other process to finish transcribing a long program.
    while not _analysis_lock.acquire(timeout=.10):
        check(cancel)
    try:
        check(cancel)
        slot=(str(Path(cache_dir).absolute()),str(project.get("id","")))
        prior=_analysis_cache.get(slot)
        old=prior[1] if prior else None
        pin=params.get("analysisId")
        refresh=flag(params,"refresh")
        transcribing=name in ("audio_transcribe","audio_analyze_edits")
        aligning=name=="subtitles_align_to_speech"
        if (name in ("timeline_cut","audio_preview_cuts") or "analysisId" in params) and (
                not isinstance(pin,str) or not pin or refresh or old is None or old.id!=pin):
            raise SpeechError("analysisId 无效或已过期，请重新读取当前时间线的语音分析。")
        language=_language(params.get("language",old.language if old else
                                      (_preference(settings,"language","auto") or "auto")))
        default=old.source if old and (pin or not (transcribing or aligning)) else "narration"
        mode=params.get("speechInput",default)
        if mode not in ("narration","recording"):
            raise SpeechError("speechInput 仅接受 narration 或 recording。")
        key=(_audio_key(project,mode),language)
        same=old is not None and prior[0]==key and not refresh
        if pin or not (transcribing or aligning):
            if not same:
                raise SpeechError("analysisId 对应的音频、语言或时间线已改变，请重新分析。")
            return old,True,key
        if same:
            _analysis_cache.move_to_end(slot)
            return old,True,key
        source="dialogue" if mode=="narration" else "recording"
        options=None if aligning else _model_settings(settings,language,refresh)
        check(cancel)
        snapshot=None
        if preparation is not None and transcribing and mode=="narration" and not refresh:
            snapshot=preparation.claim(key,options,cancel)
        reused=snapshot is not None
        if not reused:
            with mix_file(project,cache_dir,source,cancel) as path:
                audio=Evidence(path,project,cancel)
                if aligning:
                    return audio,False,key
                recognition=_recognize_cached(path,options,lambda _:None,cancel)
            check(cancel)
            snapshot=Transcript(audio,recognition,mode,language,cancel)
        check(cancel)
        if key[0]!=_audio_key(project,mode):
            raise SpeechError("识别期间音频素材发生更改，请重新分析。")
        _analysis_cache[slot]=(key,snapshot)
        _analysis_cache.move_to_end(slot)
        while len(_analysis_cache)>3:
            _analysis_cache.popitem(last=False)
        return snapshot,reused,key
    finally:
        _analysis_lock.release()


def analyze(project,cache_dir,settings_dict,name,params,cancel=lambda:False,*,preparation=None) -> dict:
    """Resolve MCP read operations or edits without mutating the document.

    The caller applies ranges/cues in one edit after checking its revision.
    Interpreter, model and processing preferences must come from QSettings.
    Client parameters can only select a speech mode, a language or edit data.
    """
    check(cancel)
    if name not in _ANALYZE_TOOLS or not isinstance(params,dict):
        raise SpeechError("未知语音操作或参数无效。")
    params=deepcopy(params)
    duration=number(project.get("duration",0),"duration")
    fps=number(project.get("fps",30),"fps")
    if duration<=0 or fps<=0:
        raise SpeechError("当前时间线为空或帧率无效。")
    analyzed=any(k in params for k in ("analysisId","wordRanges","pauses","pauseGroups","tightenPausesIn"))
    if name=="timeline_cut" and not analyzed:
        return exact_ranges(params,duration)
    snapshot,reused,key=_snapshot(project,cache_dir,settings_dict or {},name,params,cancel,preparation)
    check(cancel)
    if name=="subtitles_align_to_speech":
        audio=snapshot if isinstance(snapshot,Evidence) else snapshot.audio
        result=align_existing(project,audio,cancel)
        mode=params.get("speechInput","narration") if isinstance(snapshot,Evidence) else snapshot.source
    else:
        mode=snapshot.source
        if name=="audio_transcribe":
            result=snapshot.captions(params,fps)
        elif name=="audio_analyze_edits":
            result=snapshot.review(project,params,fps,cancel)
        elif name=="subtitles_set_from_words":
            result=from_words(snapshot,params,fps,cancel)
        else:
            result=resolve(snapshot,params,fps,cancel,preview=name=="audio_preview_cuts")
    check(cancel)
    if key[0]!=_audio_key(project,mode):
        raise SpeechError("语音分析期间时间线发生更改。")
    if name in ("audio_transcribe","audio_analyze_edits"):
        result["reused"]=reused
    # Do not allow a bridge client to mutate the in-memory ID mapping.
    return deepcopy(result)

