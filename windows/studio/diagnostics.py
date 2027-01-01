"""Deterministic diagnostic for a packaged app. No screen or device recording."""

from __future__ import annotations
import os
import sys
import time
from pathlib import Path
import json
import tempfile
import traceback


def verify(native=False):
    os.environ["QT_QPA_PLATFORM"] = "windows" if native else "offscreen"
    report = Path.cwd() / "dogsc-diagnostics.json"
    if report.exists():
        report = report.with_name("dogsc-diagnostics-" + str(time.time_ns()) + ".json")
    state = {"ok": False, "tests": []}
    host = None
    workspace = None

    def record(stage):
        state["tests"].append(stage)
        report.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf8")

    def check(test, text):
        if not test:
            raise RuntimeError(text)
        record(text)

    try:
        record("boot")
        import av
        import numpy as np
        import cv2
        from app import QApplication, Host, VERSION, UPSTREAM, jobs
        from . import app_dialog
        from PySide6.QtCore import QEventLoop, QTimer
        from . import storage
        from .document import project_for_render
        import capture
        from engine import export_video
        from .mcp_server import APPLICATION, CATALOG, protocol
        from .assistant import simulate

        app = QApplication.instance() or QApplication([])
        app.setStyle("Fusion")
        state.update(
            version=VERSION,
            upstream=UPSTREAM,
            frozen=bool(getattr(sys, "frozen", False)),
            platform=app.platformName(),
        )

        def alert(parent, title, message, *a, **k):
            raise AssertionError(f"{title}: {message}")

        app_dialog.warning = alert
        workspace = tempfile.TemporaryDirectory()
        folder = Path(workspace.name)
        if native:
            native_record(app, folder, check, state)
            state["ok"] = True
            return 0
        host = Host(app, folder / "settings", folder / "recordings")
        host.settings.setValue("recorder/introduced", True)
        host.settings.setValue("recorder/show_guide", False)
        host.settings.setValue("edit/autosave", False)
        host.shell.prefs.set("introduced", True)
        host.start()
        app.processEvents()
        check(not host.icon.isNull() and host.shell.phase == "home", "home and icon")
        host.shell.show_bar()
        app.processEvents()
        check(host.shell.bar.body.width() == 358, "recorder")
        check(
            hasattr(capture, "Recorder") and (Path(capture.__file__).parent / "DogCapture.dll").is_file(),
            "capture DLL present",
        )
        # Native enumeration is deliberately read-only and never activates a device.
        state["display_count"] = len(capture.list_displays())
        record("capture DLL loaded")
        source = folder / "试片.mp4"
        with av.open(str(source), "w") as container:
            stream = container.add_stream("libx264", rate=30)
            stream.width, stream.height = 320, 180
            stream.pix_fmt = "yuv420p"
            for i in range(45):
                data = np.zeros((180, 320, 3), dtype="uint8")
                data[:] = [40 + i, 65, 145]
                cv2.rectangle(data, (i, 10), (i + 40, 60), (200, 250, 240), -1)
                container.mux(stream.encode(av.VideoFrame.from_ndarray(data, format="bgr24")))
            container.mux(stream.encode())
        check(host.open_file(source), "open media")
        e = host.editor
        e.monitor.output.setMuted(True)
        e.monitor.seek(0.5)
        e.invoke("split")
        check(len(e.doc.data["clips"]) == 2, "split")
        e.invoke("undo")
        e.add_effect("subtitle", text="DogSC 字幕", second="Caption", duration=0.7)
        e.invoke("zoom")
        e.monitor.play()
        loop = QEventLoop()
        QTimer.singleShot(1100, loop.quit)
        loop.exec()
        e.monitor.pause()
        check(not e.monitor.canvas.frame.isNull() and not e.monitor.canvas.message, "preview")
        e.grab()
        check(len(e.doc.data["effects"]) == 2, "timeline")
        check(simulate(e.doc, [{"op": "add", "type": "marker", "start": 0.6}]).data["markers"], "local edits")
        for private in (False, True):
            tools = protocol({"id": 1, "method": "tools/list"}, folder, private=private)["result"]["tools"]
            expected = set(CATALOG) if private else set(CATALOG) | set(APPLICATION)
            check(len(tools) == len(expected) and {t["name"] for t in tools} == expected,
                  "MCP internal" if private else "MCP")
        if os.environ.get("DOGSC_TEST_BRIDGE")=="1":
            check(test_bridge(host),"MCP subprocess and open project")
        if os.environ.get("DOGSC_TEST_SPEECH")=="1":
            test_speech(check,state)
        import wave

        sound = folder / "system.wav"
        with wave.open(str(sound), "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(48000)
            wav.writeframes(
                (np.sin(np.arange(72000) * 2 * np.pi * 400 / 48000) * 500).astype("<i2").tobytes()
            )
        e.doc.data["clips"][0]["system_audio"] = str(sound)
        project = folder / "demo.dogscproject"
        packaged = storage.save(e.doc.data, project, create=True)
        restored, _, _ = storage.load(project)
        check(packaged == restored, "portable project round-trip")
        packed = json.loads((project / "project.json").read_text("utf8"))
        check(packed["version"] == 28 and packed["timeline"]["sourceSequence"], "v28 manifest")
        check(verify_native_project(packed) == 3, "Swift RecorderProject load and frame evaluation")
        for codec in ("h264", "hevc", "av1", "aac"):
            out = folder / (codec + (".mp4" if codec != "aac" else ".m4a"))
            export_video(
                project_for_render(restored),
                out,
                width=320,
                height=180,
                fps=30,
                codec=codec,
                quality="medium",
                end=0.4,
            )
            with av.open(str(out)) as container:
                n = sum(1 for _ in container.decode(**({"video": 0} if codec != "aac" else {"audio": 0})))
            check(n == 12 if codec != "aac" else n > 0, "export " + codec)
        from motion import render_motion

        effect = render_motion(
            restored,
            host.resources,
            host.cache_dir,
            '<body style="margin:0;background:transparent"><div style="position:absolute;left:0;top:0;width:50vw;height:50vh;background:#169ce6"></div></body>',
            duration=0.5,
        )
        with av.open(str(effect["path"])) as video:
            frames = [frame.to_ndarray(format="rgba") for frame in video.decode(video=0)]
        state["motion"] = {
            "frames": len(frames),
            "alpha": sorted(set((int(f[42, 85, 3]), int(f[-5, -5, 3])) for f in frames)),
        }
        check(len(frames) == 15 and state["motion"]["alpha"] == [(255, 0)], "HTML motion and alpha")
        test_canvas(e, check)
        state["ok"] = True
    except BaseException:
        state["error"] = traceback.format_exc()
    finally:
        try:
            if host:
                if host.editor:
                    host.editor._force = True
                host.quit_app()
                app.processEvents()
                jobs.shutdown()
            if workspace:
                workspace.cleanup()
        except Exception:
            state["ok"] = False
            state["shutdown"] = traceback.format_exc()
        record("exit")
    return 0 if state["ok"] else 1


def verify_native_project(packed):
    """Decode the saved tree in RecorderCore, never the Windows edit projection.

    The diagnostic media are synthetic. Give the Swift scene evaluator clocks
    spanning the referenced media ranges and sample the beginning, middle and
    end. No files are resolved from the graph in this check.
    """
    import math
    from engine.native_scene import Snapshot
    from formats.common import PRIMARY

    duration = 0.0
    sources = {}
    for clip in packed["timeline"]["sourceSequence"]["segments"]:
        duration += clip["sourceDuration"] / clip["playbackRate"]
        if clip.get("media"):
            continue
        key = clip.get("sourceID") or PRIMARY
        descriptor = sources.setdefault(key, dict(id=key, aspect=16/9, duration=0.))
        descriptor["duration"] = max(descriptor["duration"], clip["sourceStart"] + clip["sourceDuration"])
    data = dict(project=packed, sources=list(sources.values()), duration=duration,
                framesPerSecond=packed["exportSettings"]["frameRate"])
    scene = Snapshot(data, (None,) * len(sources))
    checked = 0
    for timestamp in (0., duration / 2, max(0., duration - .001)):
        values = scene.frame(timestamp, 1920, 1080, 16/9)
        if len(values) < 112 or not all(map(math.isfinite, values)):
            raise ValueError("Invalid Swift scene result")
        checked += 1
    return checked


def test_canvas(editor, check):
    """Exercise the same native bridges and input path after ZIP extraction."""
    from PySide6.QtCore import QPointF, QEvent, QRect, Qt
    from PySide6.QtGui import QImage, QMouseEvent, QPainter
    from PySide6.QtWidgets import QApplication
    from engine.sticker_blur import apply
    from engine.native_motion import geometry

    raster = QImage(168,94,QImage.Format.Format_ARGB32_Premultiplied)
    raster.fill(0xff000000)
    with QPainter(raster) as painter:
        painter.fillRect(QRect(84,0,84,94),Qt.GlobalColor.white)
    apply(raster, 8.0)
    check(0 < raster.pixelColor(83,40).red() < 255 and raster.pixelColor(35,40).red()==0,
          "native layer blur")

    m = editor.monitor
    c = m.canvas
    doc = editor.doc
    m.seek(.64)
    item = doc.add_effect("tilt",0.,1.35,x=.5,y=.5,pitch=2.,yaw=3.,roll=0.,scale=1.,
                          perspective=.65,transition=.12,exit_transition=.12)
    editor.changed_selection()
    c._sync_tools()
    s = c.controls.shape()
    check(s and len(s.grips)==4 and s.puck is not None and c.quick.bar is not None,
          "3D canvas and floating toolbar")
    p = s.puck+QPointF(56,20)
    delta = QPointF(32,-16)
    left = Qt.MouseButton.LeftButton
    none = Qt.MouseButton.NoButton
    for kind,pos,button,buttons in (
            (QEvent.Type.MouseButtonPress,p,left,left),
            (QEvent.Type.MouseMove,p+delta,none,left),
            (QEvent.Type.MouseButtonRelease,p+delta,left,none)):
        event = QMouseEvent(kind,pos,c.mapToGlobal(pos),button,buttons,Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(c,event)
    expected = geometry(2.,3.,32.,-16.,tilt=True)
    check((item["pitch"],item["yaw"])==expected[:2] and c.drag is None and not c.grab().isNull(),
          "3D drag with original gesture geometry")
    doc.undo()
    saved=doc.lookup(item["id"])
    check(saved and (saved["pitch"],saved["yaw"])==(2.,3.),"undo canvas drag")
    before = doc.revision
    m.volume.setValue(35)
    m.mute.click()
    quiet = m.output.volume()==0
    m.mute.click()
    check(quiet and abs(m.output.volume()-.35)<1e-5 and doc.revision==before,
          "preview volume and mute")


def test_bridge(host):
    from PySide6.QtCore import QProcess,QTimer,QEventLoop
    host.settings.setValue("ai/mcp",True)
    host.update_bridge()
    process=QProcess()
    args=["--mcp","--data-dir",str(host.data)]
    if not getattr(sys,"frozen",False):
        args.insert(0,str(Path(__file__).resolve().parents[1]/'bootstrap.py'))
    try:
        process.start(sys.executable,args)
        if not process.waitForStarted(6000):
            return False
        query={"jsonrpc":"2.0","id":7,"method":"tools/call","params":{"name":"project_summary"}}
        process.write((json.dumps(query)+"\n").encode("utf8"))
        process.closeWriteChannel()
        loop=QEventLoop()
        process.finished.connect(loop.quit)
        timeout=QTimer()
        timeout.setSingleShot(True)
        timeout.timeout.connect(loop.quit)
        timeout.start(22000)
        loop.exec()
        timeout.stop()
        if process.state()!=QProcess.ProcessState.NotRunning or process.exitCode()!=0:
            return False
        packet=json.loads(bytes(process.readAllStandardOutput()))
        summary=json.loads(packet["result"]["content"][0]["text"])
        return summary["effect_count"]==2 and summary["duration"]==host.editor.doc.duration
    finally:
        if process.state()!=QProcess.ProcessState.NotRunning:
            process.kill()
            process.waitForFinished(3000)
        host.settings.setValue("ai/mcp",False)
        host.update_bridge()


def test_speech(check,state):
    from speech.local import python_path,local_models,translation_model,recognize
    from speech.analysis import _words,make_cues,align_second
    model=translation_model(local_models())
    worker=Path(python_path())
    appdir=Path(sys.executable).parent
    check(worker==appdir/"DogSCSpeech"/"DogSCSpeech.exe" and model==appdir/"models"/"faster-whisper-small",
          "portable speech assets")
    response=recognize(Path.cwd()/"synthetic.wav",dict(python=str(worker),model=str(model),device="cpu",
                       language="zh",mode="bilingual",vad=True),lambda e:None,lambda:False)
    primary=response["transcribe"]
    translated=response["translate"]
    cues=make_cues(primary,30)
    align_second(cues,[word for segment in translated for word in _words(segment)])
    state["speech"]=[(c["text"],c["second"]) for c in cues]
    check(bool(cues) and all(c["duration"]>0 for c in cues) and
          any(any("a"<=x.casefold()<="z" for x in c["second"]) and c["text"] for c in cues),
          "offline Chinese and English subtitles")


def native_record(app, folder, check, state):
    """Record a moving patch inside this process. No display or device input."""
    import av
    import numpy as np
    from PySide6.QtCore import Qt, QTimer, QEventLoop
    from PySide6.QtWidgets import QWidget
    from PySide6.QtGui import QPainter, QColor
    from concurrent.futures import ThreadPoolExecutor
    from capture import CaptureConfig, Recorder, recover_recording
    from engine import export_video
    from .document import Document
    from . import storage

    app.setQuitOnLastWindowClosed(False)

    class TestSurface(QWidget):
        count = 0

        def paintEvent(self, event):
            self.count += 1
            with QPainter(self) as p:
                p.fillRect(self.rect(), QColor("#172740"))
                p.fillRect((self.count * 13) % 520, 96, 91, 95, QColor("#35efd4"))

    surface = TestSurface(
        None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowDoesNotAcceptFocus | Qt.WindowTransparentForInput
    )
    surface.setAttribute(Qt.WA_ShowWithoutActivating)
    bounds = app.primaryScreen().availableGeometry()
    surface.setFixedSize(640, 360)
    surface.move(bounds.right() - 16, bounds.bottom() - 30)
    surface.show()
    app.processEvents()
    hwnd = int(surface.winId())
    phase = QTimer(surface)
    phase.setTimerType(Qt.TimerType.PreciseTimer)
    phase.timeout.connect(surface.update)
    phase.start(14)
    project = folder / "录制.dogscproject"

    def work():
        cfg = CaptureConfig(
            project,
            mode="window",
            target_id=str(hwnd),
            window_pid=os.getpid(),
            keyboard=False,
            fps=60,
            cursor=False,
            camera=None,
            microphone=None,
            system_audio=False,
        )
        recorder = Recorder(cfg)
        recorder.start()
        try:
            time.sleep(0.85)
            recorder.pause()
            time.sleep(0.16)
            recorder.resume()
            time.sleep(0.85)
        finally:
            result = recorder.stop()
        if recorder.error:
            raise RuntimeError(str(recorder.error))
        return result

    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            worker = pool.submit(work)
            loop = QEventLoop()
            check_done = QTimer(surface)
            check_done.timeout.connect(lambda: loop.quit() if worker.done() else None)
            check_done.start(25)
            loop.exec()
            result = worker.result()
    finally:
        phase.stop()
        surface.close()
    check(
        not any([result.pointer, result.camera, result.system_audio, result.microphone]),
        "isolated process-owned window",
    )
    with av.open(str(result.screen)) as media:
        positions = []
        for frame in media.decode(video=0):
            data = frame.to_ndarray(format="rgb24")
            row = data[round(frame.height * 0.38), :, 1]
            lit = np.flatnonzero(row > 140)
            if len(lit):
                positions.append(int(lit[0]))
    n = len(positions)
    state.update(
        frames=n,
        duration=result.duration,
        width=result.width,
        height=result.height,
        distinct=len(set(positions)),
    )
    check(
        abs(n - 60 * result.duration) <= 2 and n > 75 and state["distinct"] >= 14,
        "native WGC 60 fps with pause and resume",
    )
    check(abs(recover_recording(project).duration - result.duration) < 0.01, "recording recovery")
    path = storage.capture_project(result, [0.5])
    doc = Document(storage.load(path)[0])
    doc.cut_ranges([(0.6, 0.94)])
    doc.freeze(0.4, 0.2)
    doc.add_effect("subtitle", 0.04, 0.4, text="测试", second="Test")
    storage.save(doc.data, project)
    restored = storage.load(path)[0]
    check(
        len(restored["clips"]) >= 3 and len(restored["markers"]) == 1 and restored == doc.data,
        "edit, save and reopen",
    )
    out = folder / "成片.mp4"
    export_video(restored, out, width=640, height=360, fps=60, codec="av1", quality="high")
    with av.open(str(out)) as media:
        frames = sum(1 for _ in media.decode(video=0))
    check(abs(frames - restored["duration"] * 60) < 1.01, "native AV1 export")
