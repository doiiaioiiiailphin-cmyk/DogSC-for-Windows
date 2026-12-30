"""Optional offline integration, with test-only Windows SAPI speech sent to a file."""
from __future__ import annotations

import sys
import os
import shutil
from pathlib import Path
import tempfile
from time import monotonic


def check_stream(path, program, model):
    import av
    import base64
    import json
    from speech.local import _spawn
    from speech.prompter import Script
    with av.open(str(path)) as source:
        converter = av.AudioResampler(format="s16", layout="mono", rate=16000)
        audio = [frm.to_ndarray().tobytes() for src in source.decode(audio=0)
                 for frm in converter.resample(src)]
        audio += [frm.to_ndarray().tobytes() for frm in converter.resample(None)]
    pcm = b"".join(audio)
    request = {"mode":"follow", "language":"zh", "model":str(model), "device":"auto"}
    lines = [request] + [{"pcm":base64.b64encode(chunk).decode("ascii")}
                        for chunk in (pcm[:66_000], pcm[:192_000])]
    started = monotonic()
    with _spawn(program) as proc:
        try:
            output,_ = proc.communicate("".join(json.dumps(line)+"\n" for line in lines), timeout=50)
        except BaseException:
            proc.kill()
            raise
    replies = [json.loads(line) for line in output.splitlines() if line.startswith("{")]
    assert proc.returncode==0 and replies[-1]["event"]=="done",replies
    text = [r["text"] for r in replies if r["event"]=="words"]
    script = Script("这是一个本地语音测试，请生成英文字幕。下一段")
    positions = [script.update(words) for words in text]
    print("follow", text, positions, "seconds", round(monotonic()-started,2))
    assert len(text) == 2 and positions[-1] >= 10 and positions[-1] >= positions[0]


def run(portable=False,small=False):
    import win32com.client
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from speech.local import local_models, python_path, recognize
    build=Path(__file__).resolve().parents[1]/".build"
    release=build.parent/"release"/"DogSC"
    published=portable and (release/"DogSC.exe").is_file()
    models = [(release if published else build)/"models"/"faster-whisper-small"] if small else local_models()
    if not models:
        raise RuntimeError("No local faster-whisper model installed.")
    scratch = Path(__file__).parents[1]/"speech"/".work"
    scratch.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=scratch) as tmp:
        path = Path(tmp) / "字幕测试.wav"
        speech = win32com.client.Dispatch("SAPI.SpVoice")
        chinese = [v for v in speech.GetVoices() if "Chinese" in v.GetDescription()]
        if not chinese:
            raise RuntimeError("This test needs a local Windows Simplified Chinese voice.")
        speech.Voice = chinese[0]
        target = win32com.client.Dispatch("SAPI.SpFileStream")
        target.Open(str(path), 3, False)
        speech.AudioOutputStream = target
        speech.Rate = -1
        try:
            text=("这是一个本地语音测试，请生成英文字幕。" if small else
                  "本地语音测试，生成字幕。" if portable else
                  "这是一个本地语音识别测试。我们正在检查录制和剪辑功能。下一步，将为这段视频生成字幕。")
            speech.Speak(text,0)
        finally:
            target.Close()
        print("Generated artificial test speech.", path.stat().st_size, flush=True)
        started = monotonic()
        def progress(event):
            print(event["event"], event.get("task"), event.get("device"), flush=True)
        program=python_path()
        if portable:
            program=(release if published else build/"speech")/"DogSCSpeech"/"DogSCSpeech.exe"
            if not program.is_file():
                raise FileNotFoundError(program)
            # The helper must work with no Python, CUDA or FFmpeg on PATH.
            system=Path(os.environ["SystemRoot"])
            os.environ["PATH"]=os.pathsep.join((str(system/"System32"),str(system)))
            os.environ.pop("CUDA_PATH",None)
            assert not shutil.which("ffmpeg.exe") and not shutil.which("python.exe")
        result = recognize(path, dict(python=program, model=str(models[0]), language="zh",
                                      mode="original" if portable and not small else "bilingual",device="auto",
                                      vad=True), progress, lambda:False)
        transcript = "".join(x["text"] for x in result["transcribe"])
        target = "".join(x["text"] for x in result["translate"])
        print("source", transcript)
        print("translation", target)
        print(result["device"], "seconds", round(monotonic()-started,2))
        if portable:
            assert result["device"]=="cpu" and any(row.get("words") for row in result["transcribe"])
        if small:
            from speech.analysis import _usable_english,make_cues,align_second,_words
            assert _usable_english(transcript,target),target
            cues=make_cues(result["transcribe"],10)
            align_second(cues,[word for seg in result["translate"] for word in _words(seg)])
            assert cues and any(cue["second"] for cue in cues)
            print("bilingual",[(c["text"],c["second"]) for c in cues])
            check_stream(path, program, models[0])
        if "字幕" not in transcript and "测试" not in transcript:
            raise RuntimeError("No recognizable test words in the local transcript.")


if __name__ == "__main__":
    if sys.argv[1:] not in (["--local-sapi"],["--local-sapi","--portable"],
                            ["--local-sapi","--portable","--small"]):
        raise SystemExit("Pass --local-sapi to run against the existing local Whisper model.")
    run("--portable" in sys.argv,"--small" in sys.argv)
