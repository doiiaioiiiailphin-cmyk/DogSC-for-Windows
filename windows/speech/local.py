"""Locate user-installed, offline CTranslate2 models and run an isolated worker."""
from __future__ import annotations

from collections import deque
import json
import os
from pathlib import Path
from queue import Empty, Queue
import shutil
import subprocess
import sys
from threading import Thread


class SpeechError(RuntimeError):
    pass


class Cancelled(SpeechError):
    pass


WORKER_NAME = "DogSCSpeech.exe"


def _app_dir() -> Path:
    if getattr(sys,"frozen",False):
        return Path(sys.executable).absolute().parent
    root = Path(__file__).absolute().parents[1]
    # A source launch may reuse the already verified local speech runtime.
    # Never search a project's parent, the process working directory or PATH.
    release = root / "release" / "DogSC"
    if (not (root / "DogSCSpeech" / WORKER_NAME).is_file()
            and (release / "DogSCSpeech" / WORKER_NAME).is_file()
            and (release / "models" / "faster-whisper-small" / "model.bin").is_file()):
        return release
    return root


def bundled_worker() -> str:
    """Resolve from the application directory, never from an open project."""
    worker = _app_dir() / "DogSCSpeech" / WORKER_NAME
    return str(worker) if worker.is_file() else ""


def local_models() -> list[Path]:
    """Only inspect standard cache folders. Never contact a model hub."""
    home = Path(os.environ.get("HF_HOME") or (Path.home()/".cache"/"huggingface"))
    roots = [home / "hub"]
    for key in ("HF_HUB_CACHE", "HUGGINGFACE_HUB_CACHE"):
        if os.environ.get(key):
            roots.insert(0, Path(os.environ[key]))
    found = []
    portable = []
    for base in (_app_dir() / "models", _app_dir() / "DogSCSpeech" / "models"):
        try:
            for model in sorted(base.glob("*")):
                if model.is_dir() and {"model.bin","tokenizer.json","config.json"} <= {
                        f.name for f in model.iterdir()}:
                    portable.append(model.absolute())
        except OSError:
            continue
    for root in dict.fromkeys(roots):
        try:
            for model in sorted(root.glob("models--*whisper*/snapshots/*")):
                # A model.bin symlink may live on a sleeping, mapped drive.
                # Only validate the files when starting the worker.
                if {"model.bin", "tokenizer.json", "config.json"} <= {f.name for f in model.iterdir()}:
                    found.append(model.absolute())
        except OSError:
            continue
    cached=sorted(dict.fromkeys(found), key=lambda p: ("large-v3" not in str(p).lower(),str(p)))
    return list(dict.fromkeys(portable+cached))


def model_name(path: Path) -> str:
    return path.parent.parent.name.split("--")[-1] if path.parent.name=="snapshots" else path.name


def translation_model(available: list[Path]) -> Path | None:
    return next((p for p in available if model_name(p).casefold() in
                 ("small","faster-whisper-small","whisper-small")),None)


def python_path() -> str:
    return bundled_worker() or _external_python()


def _external_python() -> str:
    candidates = []
    if not getattr(sys, "frozen", False):
        candidates.append(sys.executable)
    env_path = shutil.which("python.exe" if os.name == "nt" else "python3")
    if env_path:
        candidates.append(env_path)
    if os.name == "nt":
        import winreg
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(hive, r"Software\Python\PythonCore") as versions:
                    for index in range(winreg.QueryInfoKey(versions)[0]):
                        version = winreg.EnumKey(versions, index)
                        try:
                            prefix = winreg.QueryValue(versions, version + r"\InstallPath")
                            candidates.append(str(Path(prefix)/"python.exe"))
                        except OSError:
                            pass
            except OSError:
                continue
    usable = []
    for path in dict.fromkeys(Path(p).absolute() for p in candidates if p):
        if "windowsapps" in str(path).lower() or not path.is_file():
            continue
        if path.parent == Path.cwd() and str(path) != sys.executable:
            continue
        if (path.parent/"Lib"/"site-packages"/"faster_whisper"/"__init__.py").is_file():
            return str(path)
        usable.append(path)
    return str(usable[0]) if usable else ""


def _clean_environment():
    env = dict(os.environ)
    for name in list(env):
        if name.startswith("_PYI_") or name in ("PYTHONPATH", "PYTHONHOME", "_MEIPASS2"):
            env.pop(name)
    if hasattr(sys, "_MEIPASS"):
        root = os.path.normcase(os.path.abspath(sys._MEIPASS))
        env["PATH"] = os.pathsep.join(p for p in env.get("PATH", "").split(os.pathsep)
                                    if p and not os.path.normcase(os.path.abspath(p)).startswith(root))
    env.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1",
               PYINSTALLER_RESET_ENVIRONMENT="1")
    return env


def _spawn(python):
    if not python or not Path(python).is_file():
        raise SpeechError("请选择已安装 faster-whisper 的 python.exe。")
    cmd = [str(Path(python).absolute())]
    if Path(python).name.casefold()!=WORKER_NAME.casefold():
        script = Path(__file__).resolve().with_name("whisper_worker.py")
        if not script.is_file():
            raise SpeechError("缺少本地语音识别脚本 whisper_worker.py。")
        cmd += ["-I", "-B", "-X", "utf8", "-u", str(script)]
    kwargs = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    # No shell and no project-controlled executable, Python path or model id.
    try:
        return subprocess.Popen(cmd, cwd=str(Path(cmd[0]).parent), env=_clean_environment(),
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                encoding="utf-8", errors="replace", **kwargs)
    except OSError as exc:
        raise SpeechError("本地语音识别进程启动失败。"+str(exc)) from exc


def _one_run(python, request, notify, cancel):
    proc = _spawn(python)
    incoming = Queue()
    log = deque(maxlen=3)
    error = None
    result = {"transcribe": [], "translate": [], "device": "", "language": ""}
    finished = False

    def reader():
        try:
            for line in proc.stdout:
                incoming.put(line)
        finally:
            incoming.put(None)

    thread = Thread(target=reader, name="DogSC-WhisperReader", daemon=True)
    thread.start()
    try:
        try:
            proc.stdin.write(json.dumps(request, ensure_ascii=False) + "\n")
            proc.stdin.close()
        except BrokenPipeError:
            # Drain the bootloader diagnostics before returning a failure.
            pass
        while True:
            if cancel():
                raise Cancelled()
            try:
                line = incoming.get(timeout=.1)
            except Empty:
                continue
            if line is None:
                break
            try:
                obj = json.loads(line)
            except ValueError:
                log.append(line.strip()[-240:])
                continue
            if not isinstance(obj, dict):
                continue
            event = obj.get("event")
            if event == "segment":
                result[obj["task"]].append(obj)
            elif event == "error":
                error = obj.get("text")
            elif event == "done":
                finished = True
                result.update(device=obj.get("device"), language=obj.get("language"))
            notify(obj)
        while proc.poll() is None:
            if cancel():
                raise Cancelled()
            try:
                proc.wait(timeout=.15)
            except subprocess.TimeoutExpired:
                pass
        code=proc.returncode
        if code != 0 or not finished:
            raise SpeechError(error or ("语音识别进程未正常结束。 " + " ".join(log) + f" ({code})"))
        return result
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        thread.join(1)
        proc.stdout.close()
        if not proc.stdin.closed:
            try:
                proc.stdin.close()
            except BrokenPipeError:
                pass


def recognize(path: Path, options: dict, notify, cancel):
    model = Path(options["model"]).expanduser().absolute()
    if not model.is_dir():
        raise SpeechError("请选择本地 faster-whisper 模型文件夹。")
    request = dict(model=str(model), audio=str(Path(path).absolute()),
                   language=options.get("language", "auto"), mode=options.get("mode", "original"),
                   device=options.get("device", "auto"), vad=options.get("vad", True),
                   prompt=options.get("prompt", ""), distilled="distil" in str(model).lower())
    attempted_cuda = False

    def stage(info):
        nonlocal attempted_cuda
        if info.get("event") == "loading" and info.get("device") == "cuda":
            attempted_cuda = True
        notify(info)
    if cancel():
        raise Cancelled()
    program = options.get("python") or python_path()
    if program and Path(program).name.casefold()==WORKER_NAME.casefold() and not Path(program).is_file():
        # A portable folder may have been moved after the previous launch.
        program=python_path()
    try:
        return _one_run(program, request, stage, cancel)
    except Cancelled:
        raise
    except SpeechError:
        if not attempted_cuda or request["device"] != "auto" or cancel():
            raise
        notify({"event": "retry", "device": "cpu"})
        request["device"] = "cpu"
        return _one_run(program, request, notify, cancel)
