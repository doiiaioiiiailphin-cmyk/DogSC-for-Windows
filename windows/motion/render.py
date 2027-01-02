"""Background pre-render job. The editor itself never imports Qt WebEngine."""
from __future__ import annotations

import base64
from collections import OrderedDict
import json
import math
import os
import queue
import subprocess
import threading
from dataclasses import replace
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time
from uuid import uuid4

from .document import MotionDocument, read_local, _duration


def motion_process(parent=None):
    from PySide6.QtCore import QProcess, QProcessEnvironment

    root = Path(__file__).resolve().parent.parent
    args = ["--motion-worker"]
    if not getattr(sys, "frozen", False):
        args.insert(0, str(root / "bootstrap.py"))
    process = QProcess(parent)
    process.setWorkingDirectory(str(root))
    env = QProcessEnvironment.systemEnvironment()
    env.insert("PYTHONDONTWRITEBYTECODE", "1")
    env.insert("PYTHONUTF8", "1")
    process.setProcessEnvironment(env)
    process.setStandardErrorFile(QProcess.nullDevice())
    process.start(sys.executable, args)
    return process


class _Worker:
    """Pipe transport for off-thread bakes and preview frames.

    PySide's blocking QProcess reads hold the interpreter lock on Windows.
    A Python pipe reader releases it, including while Chromium is starting
    or painting a slow frame. Keep the designer's signal-driven QProcess.
    """
    def __init__(self, *, background=False):
        root = Path(__file__).resolve().parent.parent
        args = [sys.executable]
        if not getattr(sys, "frozen", False):
            args.append(str(root / "bootstrap.py"))
        args.append("--motion-worker")
        self.process = subprocess.Popen(
            args, cwd=root, env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1"),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=(getattr(subprocess, "CREATE_NO_WINDOW", 0) |
                           (getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0) if background else 0)))
        self.messages = queue.Queue()
        self.reader = threading.Thread(target=self._read, daemon=True, name="DogSC-MotionPipe")
        self.reader.start()

    def _read(self):
        try:
            with self.process.stdout as stream:
                for line in stream:
                    msg = json.loads(line)
                    if "pixel_bytes" in msg:
                        count = msg.pop("pixel_bytes")
                        if not isinstance(count, int) or not 0 <= count <= 4096 * 2160 * 4:
                            raise ValueError("标题预览帧大小错误")
                        msg["rgba"] = stream.read(count)
                        if len(msg["rgba"]) != count:
                            raise EOFError("标题预览帧不完整")
                    self.messages.put(msg)
        except (OSError, ValueError, EOFError) as exc:
            self.messages.put({"error": str(exc)})
        finally:
            self.messages.put(None)

    def send(self, payload):
        stream = self.process.stdin
        stream.write(json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf8") + b"\n")
        stream.flush()

    def receive(self, cancel, deadline):
        while True:
            if cancel():
                raise InterruptedError()
            if time.monotonic() > deadline:
                raise TimeoutError("HTML 动效渲染超时")
            try:
                msg = self.messages.get(timeout=.05)
            except queue.Empty:
                continue
            if msg is None:
                return None
            if "error" in msg:
                raise RuntimeError(msg["error"])
            return msg

    def close(self):
        try:
            self.process.stdin.close()
        except BrokenPipeError:
            pass
        try:
            self.process.wait(.25)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        self.reader.join(.5)


class PreviewPages:
    """Reuse isolated worker pages for interactive previews of immutable clips.

    One background owner serializes frame requests and closes its workers.
    """
    def __init__(self):
        self.processes=OrderedDict()

    def discard(self,key):
        self.processes.pop(key).close()

    def close(self):
        for key in list(self.processes):
            self.discard(key)

    def frame(self,key,width,height,source,seconds,cancel):
        token=key,width,height
        try:
            if token not in self.processes:
                html,title_canvas,duration=source()
                payload=dict(html=html,output="",width=width,height=height,fps=30,duration=duration,
                             sample_times=[0.],title_canvas=title_canvas,interactive=True)
                while len(self.processes)>=4:
                    self.discard(next(iter(self.processes)))
                child=self.processes[token]=_Worker()
                child.send(payload)
            child=self.processes[token]
            self.processes.move_to_end(token)
            child.send(dict(time=seconds))
            deadline=time.monotonic()+45
            while (msg:=child.receive(cancel,deadline)) is not None:
                if "png" in msg:
                    return base64.b64decode(msg["png"],validate=True)
            raise RuntimeError("HTML 动效渲染异常退出")
        except Exception:
            if token in self.processes:
                self.discard(token)
            raise


def _invoke(payload, progress, cancel):
    if cancel():
        raise InterruptedError()
    # The movie can take many seconds. Let interaction and live canvas reads
    # win CPU time while its full-size title frames are being encoded.
    worker = _Worker(background=bool(payload.get("title_canvas") and not payload.get("sample_times")))
    done = False
    elements = []
    try:
        worker.send(payload)
        worker.process.stdin.close()
        deadline = time.monotonic() + 45
        while (message := worker.receive(cancel, deadline)) is not None:
            if "elements" in message:
                elements = message["elements"]
            if "progress" in message:
                progress(min(.995, float(message["progress"])))
                deadline = time.monotonic() + 30
            if message.get("done"):
                done = True
        code = worker.process.wait(timeout=5)
        if code != 0 or not done:
            raise RuntimeError(f"HTML 动效渲染异常退出 ({code})")
        return elements
    finally:
        worker.close()


def _verify(path, payload):
    import av

    expected = math.ceil(float(payload["fps"]) * payload["duration"] - 1e-7)
    with av.open(str(path)) as movie:
        video = movie.streams.video[0]
        if (video.frames != expected or video.codec_context.name != "qtrle"
                or video.width != payload["width"] or video.height != payload["height"]
                or video.codec_context.pix_fmt != "argb"):
            raise ValueError("动效视频的透明通道、画幅或帧数异常")
        if next(movie.decode(video=0), None) is None:
            raise ValueError("动效视频没有可读画面")


def _document(source):
    if isinstance(source, Path):
        source = read_local(source)
    return MotionDocument.parse(source) if isinstance(source, str) else source


def inspect_motion(project: dict, resources: Path, item: dict, t: float, *, cancel=lambda: False):
    """Measure a paused local-time frame using the isolated renderer, without a video write."""
    if cancel():
        raise InterruptedError()
    doc = _document(Path(item["html_path"]))
    time = float(t)
    if not math.isfinite(time):
        raise ValueError("无效的动效采样时间")
    payload = {
        "output": "", "width": int(project["width"]), "height": int(project["height"]),
        "duration": doc.duration, "fps": float(project["fps"]), "sample_times": [max(0., time)],
        "inspect_only": True,
        "html": doc.standalone(resources, values=item.get("properties"), edits=item.get("elementEdits")),
    }
    return _invoke(payload, lambda _: None, cancel)


def revise_motion(project: dict, resources: Path, cache_dir: Path, item: dict, *,
                  edits: dict, values=None, measure_time=None, progress=lambda _: None,
                  cancel=lambda: False, title_span=None):
    """Replace the full override map. Removed entries must also disappear in saved HTML."""
    if cancel():
        raise InterruptedError()
    doc = replace(_document(Path(item["html_path"])), edits=edits)
    prior = dict(item, elementEdits=edits)
    if title_span is not None:
        # Removing an extended hold must remove the baked property too.
        fields=doc.fields.copy()
        fields.pop("dogscTitleSpan",None)
        doc=replace(doc,fields=fields,duration=_duration(title_span))
        prior["source_duration"]=doc.duration
    measured = []
    result = render_motion(project, resources, cache_dir, doc, item=prior, values=values,
                           title_canvas=bool(item.get("title_scene_id")),
                           progress=progress, cancel=cancel, measure_time=measure_time, measured=measured)
    if item.get("type") != "motion":
        # A main-track clip is identified by the absence of "type". Do not
        # turn it into a floating layer or write layer-only placement fields.
        for key in ("type", "x", "y", "w", "h"):
            if key not in item:
                result.pop(key, None)
    return result, measured


def prepare_project_motion(project, resources: Path, cache_dir: Path, *,
                           progress=lambda _: None, cancel=lambda: False) -> list[str]:
    """Bake Mac project motions lacking a Windows preview. Run on the load worker.

    Keep all timing, links and instance-specific overrides. Multiple placements
    of the same revision share one render. Failed imports remain editable.
    """
    layers = [e for e in project.get("effects", ()) if e.get("type") == "motion"]
    pending = [e for e in (*layers, *project.get("clips", ()))
               if e.get("html_path") and not e.get("path") and e.get("motion_kind") != "rive"
               and Path(e["html_path"]).suffix.lower() != ".riv"]
    if not pending:
        return []
    renders, staged, warnings = {}, [], []
    try:
        for i, item in enumerate(pending):
            if cancel():
                raise InterruptedError()
            path = Path(item["html_path"])
            try:
                if path.suffix.lower() not in (".html", ".htm", ".dmhtml"):
                    raise ValueError("不支持的动效格式")
                key = (path, json.dumps([item.get("properties"), item.get("elementEdits")],
                                        ensure_ascii=False, sort_keys=True))
                if key not in renders:
                    renders[key] = render_motion(
                        project, resources, cache_dir, path,
                        values=item.get("properties"), edits=item.get("elementEdits"),
                        title_canvas=bool(item.get("title_scene_id")),
                        progress=lambda f: progress((i + f) / len(pending)), cancel=cancel)
                result = renders[key]
                revision = {k: result[k] for k in ("path", "html_path", "html_duration", "html_fps",
                                                   "html_size", "properties", "elementEdits",
                                                   "html_camera_slot") if k in result}
                if result.get("cameraSlot") and not item.get("cameraSlot"):
                    revision["cameraSlot"] = result["cameraSlot"]
                revision["html_name"] = item.get("html_name") or path.name
                staged.append((item, revision))
            except InterruptedError:
                raise
            except Exception as exc:
                warnings.append(f"{path.name} · {exc}")
            progress((i+1) / len(pending))
        if cancel():
            raise InterruptedError()
    except BaseException:
        for result in renders.values():
            # Outputs in this map were exclusively reserved by this worker.
            for key in ("path", "html_path"):
                Path(result[key]).unlink(missing_ok=True)
        raise
    for item, revision in staged:
        item.update(revision)
    return warnings


def preview_motion(project: dict, resources: Path, cache_dir: Path, source: MotionDocument | Path | str,
                   times, *, values=None, duration=None, edits=None, max_side=1280,
                   progress=lambda value: None, cancel=lambda: False, title_canvas=False) -> list[bytes]:
    """Return transparent PNGs in request order. Use max_side=0 for native size."""
    if cancel():
        raise InterruptedError()
    samples = [float(t) for t in times]
    if not samples:
        return []
    if not all(math.isfinite(t) and t >= 0 for t in samples):
        raise ValueError("无效的动效采样时间")
    doc = _document(source)
    seconds = doc.duration if duration is None else _duration(duration)
    width, height = int(project["width"]), int(project["height"])
    if max_side and max(width, height) > max_side:
        scale = max_side / max(width, height)
        width, height = max(2, round(width * scale)), max(2, round(height * scale))
    folder = (Path(cache_dir) / "motion").resolve()
    folder.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="preview-", dir=folder) as temp:
        payload = {
            "output": str(temp), "width": width, "height": height, "duration": seconds,
            "fps": float(project.get("fps", 30)), "sample_times": samples, "title_canvas":title_canvas,
            "html": doc.standalone(resources, values=values, duration=seconds, edits=edits),
        }
        _invoke(payload, progress, cancel)
        images = []
        for i in range(len(samples)):
            if cancel():
                raise InterruptedError()
            images.append((Path(temp) / f"{i}.png").read_bytes())
        progress(1.)
        return images


def render_motion(project: dict, resources: Path, cache_dir: Path, source: MotionDocument | Path | str,
                  *, values=None, duration=None, edits=None, item=None,
                  progress=lambda value: None, cancel=lambda: False,
                  measure_time=None, measured=None, title_canvas=False) -> dict:
    """Render authored text, a chosen local file, or an already parsed document.

    Call from an existing background job. Values override the page's defaults.
    A cancelled or failed revision never changes the previous asset pair.
    """
    if cancel():
        raise InterruptedError()
    source = _document(source)
    prior = item or {}
    properties = (prior.get("properties") or {}) | (values or {})
    element_edits = (prior.get("elementEdits") or {}) | (edits or {})
    # The source length and the current placement length can differ after a trim.
    seconds = source.duration if duration is None else _duration(duration)
    html = source.standalone(resources, values=properties, duration=seconds, edits=element_edits)
    if cancel():
        raise InterruptedError()
    folder = (Path(cache_dir) / "motion").resolve()
    folder.mkdir(parents=True, exist_ok=True)
    token = uuid4().hex
    video = folder / f"{token}.mov"
    page = folder / f"{token}.html"
    temp = folder / f"{token}.part.mov"
    payload = {
        "output": str(temp), "html": html, "duration": seconds, "title_canvas":title_canvas,
        "width": int(project["width"]), "height": int(project["height"]),
        "fps": float(project["fps"]),
    }
    if measure_time is not None:
        fps = payload["fps"]
        last = max(0, math.ceil(fps * seconds - 1e-7) - 1)
        payload["inspect_frame"] = min(last, max(0, int(measure_time * fps + 1e-7)))
    result = dict(type="motion", x=.5, y=.5, w=1., h=1.)
    result.update(prior)
    result.update(type="motion", path=str(video), html_path=str(page), properties=source.fields | properties)
    result["html_duration"] = seconds
    result["html_size"] = [payload["width"], payload["height"]]
    result["html_fps"] = payload["fps"]
    result["html_camera_slot"] = source.camera_slot
    if source.camera_slot and not prior.get("cameraSlot"):
        result["cameraSlot"] = source.camera_slot.copy()
    result["duration"] = seconds if duration is not None else float(prior.get("duration", seconds))
    if source.edits or element_edits:
        result["elementEdits"] = source.edits | element_edits
    own_page = own_movie = committed = False
    # Reserve the random name exclusively. Never clean up arbitrary input paths.
    with temp.open("xb"):
        pass
    try:
        rows = _invoke(payload, progress, cancel)
        if measured is not None and rows:
            measured.extend(rows)
        if cancel():
            raise InterruptedError()
        _verify(temp, payload)
        if cancel():
            raise InterruptedError()
        with page.open("xb") as asset:
            own_page = True
            asset.write(html.encode("utf-8"))
        temp.rename(video)
        own_movie = True
        progress(1.)
        if cancel():
            raise InterruptedError()
        committed = True
        return result
    finally:
        temp.unlink(missing_ok=True)
        if not committed:
            if own_page:
                page.unlink(missing_ok=True)
            if own_movie:
                video.unlink(missing_ok=True)
