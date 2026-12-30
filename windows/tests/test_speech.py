"""No hardware, network, user media, model loading or speaker output in these tests."""
from __future__ import annotations

from contextlib import nullcontext
import os
from pathlib import Path
import sys
import tempfile
from time import monotonic, sleep
import unittest
from unittest.mock import patch
import wave

os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
import av
import numpy as np
from PySide6.QtCore import QSettings, Qt
from PySide6.QtWidgets import QApplication

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from capture._clock import TICKS, ticks
from capture._native import AudioSample
from speech import analysis, voice, local
from speech.analysis import quiet_regions, align_second, make_cues, transcription
from speech.local import SpeechError, Cancelled
from speech import local_action, voiceover
from speech._voice_ui import VoiceoverSetup
from speech.voice_dialog import VoiceSession, _placement
from studio import theme


def sound(path, rate=48000):
    data = np.zeros((rate*3, 2), np.int16)
    tone = np.round(14500*np.sin(np.arange(rate//2)*2*np.pi*530/rate)).astype(np.int16)
    data[rate//2:rate,0]=tone
    data[rate*2:rate*2+rate//2,1]=tone
    with wave.open(str(path),"wb") as target:
        target.setparams((2,2,rate,len(data),"NONE",""))
        target.writeframes(data.tobytes())


def transcript():
    return dict(language="zh", device="test", transcribe=[
        {"text":"正在录制。开始剪辑。", "start":.3, "end":2.7,
         "words":[[.3,.6,"正在"],[.6,1.1,"录制。"],[1.3,1.8,"开始"],[1.8,2.7,"剪辑。"]]}],
        translate=[{"text":"Recording. Edit now.", "start":.2, "end":2.8,
                    "words":[[.2,1.2,"Recording."],[1.3,1.7," Edit"],[1.7,2.8," now."]]}])


class ToneDevice:
    channels = 1
    rate = 48000
    amplitude = .45
    def __init__(self,*args):
        self.time = ticks()
        self.data = (np.sin(np.arange(480)*2*np.pi*500/self.rate)
                     * self.amplitude).astype(np.float32)[:,None]
    def __enter__(self):
        return self
    def __exit__(self,*args):
        pass
    def read(self):
        if self.time + TICKS//100 > ticks():
            return None
        self.time += TICKS//100
        return AudioSample(self.data.copy(), self.time-TICKS//100, False)


class SpeechTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.configure(Path(__file__).parents[2]/"dogsc"/"Resources","zh","light")

    def setUp(self):
        self.work = Path(__file__).parents[1]/"speech"/".work"
        self.work.mkdir(exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(dir=self.work)
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)
        self.wav = self.folder/"中文 音轨.wav"
        sound(self.wav)
        self.project = {"duration":3.,"width":640,"height":360,"fps":30,
                        "clips":[{"id":"1","path":"","start":0.,"duration":3.,"speed":1.,"in":0.}],
                        "effects":[{"type":"audio","kind":"voiceover","id":"a","path":str(self.wav),
                                    "start":0.,"duration":3.}],"style":{}}
        self.settings = QSettings(str(self.folder/"test.ini"),QSettings.Format.IniFormat)
        self.addCleanup(self.settings.sync)

    def _wait(self, test, timeout=6):
        end=monotonic()+timeout
        while not test() and monotonic() < end:
            self.app.processEvents()
            sleep(.018)
        self.assertTrue(test())

    def test_silence_boundaries(self):
        spans = quiet_regions(self.wav,minimum=.4,padding=.08)
        self.assertEqual(len(spans),3)
        self.assertEqual([(round(x.start,2),round(x.end,2)) for x in spans],
                         [(0.,.42),(1.08,1.92),(2.58,3.)])
        with self.assertRaises(Cancelled):
            quiet_regions(self.wav,cancel=lambda:True)
        muted = self.folder/"blank.wav"
        with wave.open(str(muted),"wb") as target:
            target.setparams((1,2,48000,48000,"NONE",""))
            target.writeframes(bytes(96000))
        with self.assertRaises(SpeechError):
            quiet_regions(muted)

    def test_cue_split_and_translation(self):
        raw = transcript()
        cues = make_cues(raw["transcribe"],3.)
        self.assertEqual([r["text"] for r in cues],["正在录制。","开始剪辑。"])
        align_second(cues,raw["translate"][0]["words"])
        self.assertEqual([r["second"] for r in cues],["Recording.","Edit now."])
        self.assertLessEqual(cues[0]["start"]+cues[0]["duration"],cues[1]["start"])
        self.assertFalse(analysis._usable_english("测试。","测试"))
        self.assertTrue(analysis._usable_english("测试。","Testing."))
        self.assertEqual(make_cues([{"text":"outside","start":4.,"end":5.}],3.),[])

    def test_mix_cache_and_no_false_translations(self):
        model = self.folder/"offline"
        model.mkdir()
        (model/"model.bin").write_bytes(b"synthetic")
        options = dict(model=str(model), source="dialogue", mode="bilingual", python="test")
        with patch.object(analysis,"recognize",return_value=transcript()) as run:
            first = transcription(self.project,self.folder,options,lambda *_:None,lambda:False)
            second = transcription(self.project,self.folder,options,lambda *_:None,lambda:False)
            self.assertEqual(run.call_count,1)
            self.assertEqual(first,second)
            self.assertEqual(first["cues"][1]["second"],"Edit now.")
        untranslated=transcript()
        untranslated["translate"]=untranslated["transcribe"]
        with patch.object(analysis,"recognize",return_value=untranslated):
            options["reuse"]=False
            result = transcription(self.project,self.folder,options,lambda *_:None,lambda:False)
            self.assertEqual(result["notice"],"no_translation")
            self.assertFalse(result["cues"][0]["second"])
        self.assertEqual(list((self.folder/"speech").iterdir()),[])

    def test_voiceover_synthetic_and_silence(self):
        class Silent(ToneDevice):
            amplitude = 0
        for cls in [ToneDevice, Silent]:
            with patch.object(voice,"apartment",nullcontext),patch.object(voice,"AudioInput",cls):
                take = voice.VoiceTake(self.folder/"voiceover","",.38)
                take.start()
                self.assertTrue(take.done.wait(4))
                if cls is Silent:
                    self.assertTrue(take.error)
                    with self.assertRaises(SpeechError):
                        take.effect(2.)
                else:
                    self.assertFalse(take.error,take.error)
                    effect = take.effect(.25)
                    self.assertEqual(effect["start"],.25)
                    self.assertEqual(effect["audio_kind"],"voiceover")
                    # EditorOperations.speech removes type/id and forwards
                    # the remaining options to add_effect(kind, **kw).
                    from studio.operations import EditorOperations
                    import inspect
                    kwargs = {k:v for k,v in effect.items() if k not in ("type","id")}
                    inspect.signature(EditorOperations.add_effect).bind(None, "audio", **kwargs)
                    self.assertAlmostEqual(effect["duration"],.38,places=3)
                    with av.open(effect["path"]) as media:
                        self.assertGreater(len(list(media.decode(audio=0))),8)

    def test_assistant_silence_job(self):
        progress = []
        quiet = local_action(self.project,self.folder,{},"silences",{"minimum":.4},progress.append)
        self.assertEqual([(round(a,2),round(b,2)) for a,b in quiet],
                         [(0.,.42),(1.08,1.92),(2.58,3.)])
        self.assertEqual(progress[0],0.)
        self.assertEqual(progress[-1],1.)
        self.assertEqual(progress,sorted(progress))
        self.assertTrue(self.wav.exists())
        with self.assertRaises(Cancelled):
            local_action(self.project,self.folder,{},"silences",cancel=lambda:True)
        for args in (dict(source="other"),dict(minimum=.1,padding=.07),dict(threshold=float("nan"))):
            with self.assertRaises(SpeechError):
                local_action(self.project,self.folder,{},"silences",args)

    def test_assistant_transcribe_job(self):
        prefs = {"speech/model":str(self.folder), "speech/python":"trusted"}
        with patch.object(analysis,"_recognize_cached", return_value=transcript()) as runner:
            cues = local_action(self.project,self.folder,prefs,"transcribe",
                                dict(mode="bilingual",source="narration",model="untrusted",
                                     python="untrusted",language="zh-CN"))
            self.assertEqual([item["second"] for item in cues],["Recording.","Edit now."])
            settings = runner.call_args.args[1]
            self.assertEqual(settings["source"],"dialogue")
            self.assertEqual(settings["model"],str(self.folder))
            self.assertEqual(settings["python"],"trusted")
            self.assertEqual(settings["language"],"zh")
            with self.assertRaises(SpeechError):
                local_action(self.project,self.folder,prefs,"transcribe",dict(mode="other"))
            with self.assertRaises(Cancelled):
                local_action(self.project,self.folder,prefs,"transcribe",cancel=lambda:True)

    def _editor(self, position=.25):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from PySide6.QtWidgets import QWidget
        editor = QWidget()
        self.addCleanup(editor.deleteLater)
        self.addCleanup(editor.close)
        editor.voiceover = None
        editor.doc = SimpleNamespace(data=self.project, position=position, duration=self.project["duration"])
        editor.monitor = Mock(playing=False)
        editor.monitor.seek.side_effect = lambda t:setattr(editor.doc,"position",t)
        editor.timeline = Mock()
        editor.bar = theme.panel()
        editor.bar.setParent(editor)
        editor.bar.setGeometry(0,35,640,48)
        editor.buttons = {"voice":theme.tool("microphone","录制旁白")}
        theme.row(editor.bar).addWidget(editor.buttons["voice"])
        editor.resize(640,400)
        editor.show()
        self.app.processEvents()
        return editor

    def test_voice_setup_choice_and_hotplug(self):
        from capture import Device
        editor = self._editor()
        self.settings.setValue("recorder/microphone_id","test")
        with patch("speech._voice_ui.list_microphones",return_value=[Device("test","Demo"), Device("a","Other")]), \
             patch.object(voice,"AudioInput") as microphone:
            ui = VoiceoverSetup(editor,2.5,3.,self.settings)
            self.assertFalse(ui.start.isEnabled())
            ui.show()
            self._wait(lambda:ui.inputs is not None)
            self.assertTrue(ui.start.isEnabled())
            self.assertEqual(ui.input.text(),"Demo")
            self.assertEqual(ui.input.toolTip(),"跟随录制条 · Demo")
            self.assertEqual(ui.width(),300)
            menu = ui.menu()
            self.assertTrue(menu.windowFlags() & Qt.WindowType.FramelessWindowHint)
            self.assertTrue(menu.windowFlags() & Qt.WindowType.NoDropShadowWindowHint)
            self.assertTrue(menu.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground))
            self.assertEqual([a.text() for a in menu.actions()],
                             ["跟随录制条 · Demo","","系统默认","Demo","Other"])
            menu.actions()[-1].trigger()
            self.assertEqual(ui.device_id,"a")
            self.assertEqual(editor._voice_input,"a")
            ui.inputs = ui.inputs[:1]
            ui.select(ui.choice)
            self.assertEqual(ui.device_id,"test")
            self.assertIsNone(editor._voice_input)
            ui.select("")
            self.assertEqual(ui.device_id,"")
            self.assertEqual(ui.input.text(),"系统默认")
            self.assertEqual(self.settings.value("recorder/microphone_id"),"test")
            ui.reject()
            too_late = VoiceoverSetup(editor,2.76,3.,self.settings)
            too_late.show()
            self._wait(lambda:too_late.inputs is not None)
            self.assertFalse(too_late.start.isEnabled())
            too_late.reject()
            microphone.assert_not_called()

    def test_voice_dialog(self):
        from capture import Device
        from PySide6.QtCore import QTimer
        editor = self._editor(2.5)
        with patch("speech._voice_ui.list_microphones",return_value=[Device("test","Demo")]), \
             patch.object(voice,"apartment",nullcontext),patch.object(voice,"AudioInput",ToneDevice):
            timer=QTimer(editor)
            def arm():
                for ui in editor.findChildren(VoiceoverSetup):
                    if ui.isVisible() and ui.start.isEnabled():
                        ui.start.click()
                        timer.stop()
            timer.timeout.connect(arm)
            timer.start(20)
            QTimer.singleShot(3000,editor,lambda:[d.reject() for d in editor.findChildren(VoiceoverSetup)])
            effect=voiceover(editor,self.project,2.5,self.settings,self.folder)
            self.assertTrue(Path(effect["path"]).is_file())
            self.assertEqual(effect["duration"],.5)
            self.assertEqual(effect["lane"],1)
            self.assertEqual(effect["name"],"旁白 1")
            self.assertEqual(effect["volume"],.9)
            self.assertEqual(effect["fade_in"],.015)
            self.assertEqual(effect["fade_out"],.04)
            self.assertEqual(editor.doc.position,2.5)
            self.assertTrue(editor.buttons["voice"].isVisible())
            self.assertIsNone(editor.voiceover)
            editor.monitor.play.assert_not_called()
            editor.monitor.seek.assert_called_once_with(2.5)
            self.assertGreater(editor.monitor.request.call_count,1)

    def test_voice_lane_and_waveform(self):
        rows = [dict(type="audio",lane=i,audio_kind=k,start=0.,duration=1.,name=f"旁白 {i+1}")
                for i,k in enumerate(("music","voiceover","voiceover"))]
        self.assertEqual(_placement(dict(effects=rows,duration=4.,locks=["audio:1"]),1.),
                         (2,"旁白 4"))
        wave = voice.Waveform(1.)
        wave.append(np.array([.2,.7],np.float32),1000,0)
        wave.append(np.array([.8],np.float32),1000,5)
        wave.append(np.array([.1],np.float32),1000,31)
        wave.append(np.ones(3,np.float32),1000,10**10)
        np.testing.assert_allclose(wave.peaks_between(0.,.04),[.8,0.,0.,.1])
        self.assertAlmostEqual(wave.last_signal,.032)
        self.assertEqual(wave.peaks_between(10.,11.),())

    def test_camera_prompter_interaction(self):
        from threading import Event
        from types import SimpleNamespace
        from recorder.studio import Teleprompter
        from recorder.paint import Palette
        from recorder.state import Preferences
        from capture._microphone import MicrophoneWindow
        palette = Palette(self.settings)
        prefs = Preferences(self.settings,self.folder)
        prefs.set("memo","\n".join("第%d行，演示片段。"%i for i in range(48)))
        shell = SimpleNamespace(phase="recording",prefs=prefs,theme=palette,t=palette.t,
                                exclude=lambda widget:True)
        feed = MicrophoneWindow()
        recorder = SimpleNamespace(microphone_window=lambda:feed)
        memo = Teleprompter(shell)
        memo.present()
        self.app.processEvents()
        with patch("speech.prompter.Follower") as factory:
            live = factory.return_value.start.return_value
            live.done = Event()
            live.position = 160
            memo.follow(recorder)
            memo.follow(recorder)
            bar = memo.editor.verticalScrollBar()
            self.assertGreater(bar.value(),0)
            shell.phase = "paused"
            previous = bar.value()
            live.position = 225
            memo.follow(recorder)
            self.assertEqual(bar.value(),previous)
            bar.setValue(0)
            live.seek.assert_called_once_with(0)
            memo.hide()
            live.stop.assert_called_once()
            self.assertIsNone(memo._follower)
        memo.deleteLater()

    def test_worker_cancellation(self):
        path = self.folder/"whisper_worker.py"
        path.write_text("import time\nprint('{}',flush=True)\ntime.sleep(12)\n",encoding="utf8")
        started = monotonic()
        with patch.object(local,"__file__",str(self.folder/"local.py")):
            with self.assertRaises(Cancelled):
                local._one_run(sys.executable, {}, lambda _:None, lambda:monotonic()-started>.2)
        self.assertLess(monotonic()-started,3.)

    def test_voice_space_insert_and_escape_discard(self):
        from PySide6.QtCore import QTimer, Qt
        from PySide6.QtTest import QTest
        for accept in (True, False):
            editor = self._editor()
            with patch.object(voice,"apartment",nullcontext),patch.object(voice,"AudioInput",ToneDevice):
                session = VoiceSession(editor,self.project,.25,"synthetic",self.folder)
                timer = QTimer(editor)
                def key():
                    if session.phase == "recording" and session.elapsed >= .4:
                        timer.stop()
                        QTest.keyClick(editor, Qt.Key.Key_Space if accept else Qt.Key.Key_Escape)
                timer.timeout.connect(key)
                timer.start(25)
                effect = session.run()
                self.assertGreater(max(session.peaks),.1)
                self.assertEqual(editor.doc.position,.25)
                self.assertFalse(session.active)
                if accept:
                    self.assertAlmostEqual(effect["start"],.25)
                    self.assertLess(effect["duration"],1.8)
                else:
                    self.assertIsNone(effect)
                    self.assertFalse(session.take.path.exists())

    def test_voice_discard_during_device_prepare(self):
        from PySide6.QtCore import QTimer
        class Cold(ToneDevice):
            def read(self):
                return None
        editor = self._editor()
        with patch.object(voice,"apartment",nullcontext),patch.object(voice,"AudioInput",Cold):
            session = VoiceSession(editor,self.project,.25,"synthetic",self.folder)
            QTimer.singleShot(50,session,lambda:session.finish(False))
            self.assertIsNone(session.run())
            self.assertTrue(session.take.done.is_set())
            self.assertFalse(session.take.path.exists())

    def test_portable_auto_model_and_manual_override(self):
        portable=self.folder/"DogSCSpeech"/"DogSCSpeech.exe"
        portable.parent.mkdir()
        portable.write_bytes(b"placeholder-not-executed")
        model=self.folder/"models"/"faster-whisper-small"
        model.mkdir(parents=True)
        for name in ("model.bin","tokenizer.json","config.json"):
            (model/name).write_bytes(b"test-only")
        with patch.object(local,"_app_dir",return_value=self.folder):
            self.assertEqual(local.python_path(),str(portable))
            self.assertIn(model,local.local_models())
        turbo=self.folder/"faster-whisper-large-v3-turbo"
        with patch.object(analysis,"local_models",return_value=[model,turbo]), \
             patch.object(analysis,"python_path",return_value=str(portable)):
            self.assertEqual(analysis._model_settings({},"auto",False)["model"],str(turbo))
            for mode in ("english","bilingual"):
                self.assertEqual(analysis._model_settings({},"auto",False,mode)["model"],str(model))
                self.assertEqual(analysis._model_settings({"speech/model":str(turbo)},"auto",False,mode)["model"],str(turbo))


if __name__ == "__main__":
    unittest.main(verbosity=2)
