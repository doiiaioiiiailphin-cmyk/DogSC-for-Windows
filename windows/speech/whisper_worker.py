"""Offline faster-whisper bridge. This file is shipped as data, run by an
explicit external Python interpreter, and must stay independent of DogSC/Qt.
"""
from __future__ import annotations

import ctypes
import json
import os
from pathlib import Path
import sys


def emit(event: str, **fields):
    print(json.dumps(dict(event=event, **fields), ensure_ascii=False, allow_nan=False), flush=True)


def prepare():
    os.environ.update(
        HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1",
        DO_NOT_TRACK="1", TOKENIZERS_PARALLELISM="false",
    )
    handles = []
    if os.name == "nt":
        directories = []
        if getattr(sys,"frozen",False):
            # This helper has its own PyInstaller runtime and native libraries.
            # Keep the editor's Python/DLL tree out of its search path.
            base=Path(sys._MEIPASS)
            sibling=Path(sys.executable).parent
            directories.extend([base,base/"ctranslate2",base/"onnxruntime"/"capi",
                                sibling/"gpu"/"bin"])
            if os.environ.get("CUDA_PATH"):
                directories.append(Path(os.environ["CUDA_PATH"])/"bin")
        else:
            import site
            ctypes.windll.kernel32.SetDllDirectoryW(None)
            for root in site.getsitepackages():
                base = Path(root)
                if (base / "nvidia").is_dir():
                    directories.extend(sorted((base / "nvidia").glob("*/bin")))
                directories.extend([base / "torch" / "lib", base / "ctranslate2"])
        paths = list(dict.fromkeys(str(d) for d in directories if d.is_dir()))
        for path in paths:
            handles.append(os.add_dll_directory(path))
        os.environ["PATH"] = os.pathsep.join(paths + [os.environ.get("PATH", "")])
    return handles


def follow(model, language, device):
    """Recognize one rolling window at a time. No temporary audio or script files."""
    import base64
    import numpy as np
    emit("ready", device=device)
    for line in sys.stdin:
        if len(line) > 300_000:
            raise ValueError("跟读音频包过大。")
        packet = json.loads(line)
        if packet.get("stop"):
            break
        data = base64.b64decode(packet["pcm"], validate=True)
        if not 3200 <= len(data) <= 192_000 or len(data) % 2:
            raise ValueError("无效的跟读音频包。")
        audio = np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768.
        segments, _ = model.transcribe(audio, language=language, task="transcribe",
            beam_size=1, best_of=1, temperature=0., word_timestamps=False,
            condition_on_previous_text=False, vad_filter=False, without_timestamps=True,
            max_new_tokens=96)
        words = "".join(s.text for s in segments if s.no_speech_prob < .8 and s.avg_logprob > -1.25)
        emit("words", text=words.strip()[:420])
    emit("done", device=device)


def run(request: dict):
    handles = prepare()
    mode = request.get("mode", "original")
    model_path, audio_path = Path(request["model"]), Path(request.get("audio") or "")
    if mode != "follow" and not audio_path.is_file():
        raise ValueError("找不到临时音轨。")
    for name in ("model.bin", "tokenizer.json", "config.json"):
        p = model_path / name
        if not p.is_file() or not p.stat().st_size:
            raise ValueError("本地 CTranslate2 模型缺少 " + name)
    try:
        import ctranslate2
        from faster_whisper import WhisperModel
    except ImportError as exc:
        raise ValueError("所选 Python 缺少可用的 faster-whisper。 " + str(exc)) from exc

    device = request.get("device", "auto")
    if device == "auto":
        try:
            device = "cuda" if ctranslate2.get_cuda_device_count() else "cpu"
        except RuntimeError:
            device = "cpu"
        if device == "cuda" and os.name == "nt" and getattr(sys,"frozen",False):
            # A CUDA-capable driver alone does not supply the cuBLAS runtime.
            # Avoid loading a large model twice on CPU-only portable installs.
            import shutil
            if not all(shutil.which(name) for name in ("cublas64_12.dll","cublasLt64_12.dll")):
                device = "cpu"
    if device not in ("cpu", "cuda"):
        raise ValueError("无效的计算设备。")
    emit("loading", device=device)
    model = WhisperModel(str(model_path.absolute()), device=device,
                         compute_type="float16" if device == "cuda" else "int8",
                         cpu_threads=min(4 if mode == "follow" else 8, os.cpu_count() or 4),
                         local_files_only=True)
    language = request.get("language", "auto")
    multilingual = language == "multi"
    language = None if language in ("auto", "multi", "") else language
    if mode == "follow":
        return follow(model, language, device)
    passes = ["transcribe", "translate"] if mode == "bilingual" else [
        "translate" if mode == "english" else "transcribe"]
    detected = None
    for task in passes:
        if task == "translate" and mode == "bilingual" and detected == "en" and not multilingual:
            break
        options = dict(language=language, task=task, word_timestamps=True,
                       vad_filter=bool(request.get("vad", True)),
                       condition_on_previous_text=not request.get("distilled", False))
        if multilingual:
            options["multilingual"] = True
        if request.get("prompt") and task == "transcribe":
            options["initial_prompt"] = str(request["prompt"])[:600]
        emit("begin", task=task)
        segments, info = model.transcribe(str(audio_path), **options)
        detected = info.language
        emit("info", language=detected, duration=info.duration, task=task, device=device)
        for segment in segments:
            if segment.end <= segment.start or not segment.text.strip():
                continue
            words = [[float(w.start), float(w.end), w.word] for w in (segment.words or ())
                     if w.start is not None and w.end is not None and w.word]
            emit("segment", task=task, start=segment.start, end=segment.end,
                 text=segment.text, words=words)
    emit("done", device=device, language=detected)


if __name__ == "__main__":
    if sys.stdin is None or sys.stdout is None:
        raise SystemExit(2)
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8",line_buffering=True)
    try:
        run(json.loads(sys.stdin.readline()))
    except Exception as e:
        emit("error", text=(str(e) or type(e).__name__)[:1200])
        sys.exit(1)
