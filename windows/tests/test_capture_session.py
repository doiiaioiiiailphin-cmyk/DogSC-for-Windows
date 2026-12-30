"""Recording lifecycle and privacy tests with fully synthetic device boundaries."""
from __future__ import annotations

from contextlib import ExitStack, nullcontext
from io import StringIO
import json
from pathlib import Path
import sys
import tempfile
from time import monotonic, sleep
import unittest
from unittest.mock import patch

import av
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from capture import CaptureConfig, CaptureError, Device, Recorder, recover_recording
from capture import devices, recording, _pointer
from capture._clock import TICKS, ticks
from capture._native import AudioSample, VideoSample, _paired_ids, device_audio


class Pattern:
    def __init__(self, mode, target, crop, fps, camera_size):
        self.mode = mode
        self.n = 0
        self.data = np.zeros((180,320,4),np.uint8)
        self.data[:,:160,2] = 170
        self.data[:,160:,1] = 170

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def read(self):
        self.n += 1
        return VideoSample(self.data,320,180,"bgra",ticks())


class Tone:
    def __init__(self, loopback, device, pid):
        self.rate = 48000
        self.channels = 2 if loopback else 1
        self.time = ticks()
        self.freq = 440 if loopback else 880
        self.samples = np.repeat((np.sin(np.arange(480)*2*np.pi*self.freq/self.rate)*.4)
                                 .astype(np.float32)[:,None], self.channels, axis=1)

    def read(self):
        if self.time + TICKS//100 > ticks():
            return None
        start = self.time
        self.time += TICKS//100
        return AudioSample(self.samples.copy(), start, False)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass


class VirtualMouse:
    def __init__(self, *args):
        self.n = 0

    def read(self, bounds, canvas):
        self.n += 1
        return ((.3 + self.n/10000,.4), "system.arrow", self.n in (3,4), False)


class CaptureSessionTests(unittest.TestCase):
    def setUp(self):
        scratch = Path(__file__).parents[1] / "capture" / ".build"
        scratch.mkdir(parents=True, exist_ok=True)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.tmp = Path(self.stack.enter_context(tempfile.TemporaryDirectory(dir=scratch)))
        self.path = self.tmp / "录制项目.dogscproject"
        self.stack.enter_context(patch.object(recording, "VideoInput", Pattern))
        self.stack.enter_context(patch.object(recording, "AudioInput", Tone))
        self.stack.enter_context(patch.object(recording, "apartment", nullcontext))
        self.stack.enter_context(patch.object(devices, "physical_pixels", nullcontext))
        self.stack.enter_context(patch.object(_pointer, "_Mouse", VirtualMouse))
        self.stack.enter_context(patch.object(recording, "resolve_desktop",
                                 return_value=(Device("15", "Test", (-500, 0, 320,180),pid=3), (0,0,0,0))))

    def test_all_tracks(self):
        rec = Recorder(CaptureConfig(self.path, mode="window", target_id="15", fps=60,
                                     microphone="", camera="", camera_mirror=True,
                                     system_audio=True, audio_scope="window"))
        rec.start()
        try:
            self.assertEqual(rec.state, "recording")
            self.assertIsNone(rec.microphone_window())  # never follow a desktop audio input
            rec.camera_frame()
            sleep(.35)
            self.assertGreater(rec.system_level, .1)
            self.assertGreater(rec.mic_level, .1)
            frame = rec.camera_frame()
            self.assertIsNotNone(frame)
            self.assertGreater(frame[80,25,1],150)  # image mirrored for camera only
            rec.pause()
            frozen = rec.elapsed
            sleep(.15)
            self.assertEqual(rec.elapsed,frozen)
            self.assertEqual(rec.mic_level,0)
            rec.resume()
            sleep(.7)
        finally:
            result = rec.stop()
        self.assertIs(result,rec.stop())
        self.assertFalse(rec.error, rec.error)
        with self.assertRaises(CaptureError):
            rec.start()
        self.assertAlmostEqual(result.duration,rec.elapsed,delta=1/60+.001)
        for path in [result.screen, result.camera, result.system_audio, result.microphone]:
            self.assertTrue(path.is_file(),path)
            with av.open(str(path)) as media:
                self.assertAlmostEqual(media.duration / 1e6, result.duration, delta=.003)
        rows = [json.loads(row) for row in result.pointer.read_text("utf8").splitlines()]
        self.assertTrue(any(r["kind"]=="leftClick" for r in rows))
        self.assertTrue(any(r.get("isDragging") for r in rows))
        self.assertTrue(all(0 <= r["time"] <= result.duration for r in rows))
        self.assertEqual(rows[0]["time"],0)
        recovered = recover_recording(self.path)
        self.assertEqual(recovered.screen,result.screen)
        self.assertEqual(recovered.microphone,result.microphone)
        self.assertEqual(recovered.camera,result.camera)
        self.assertTrue(result.camera_mirror)
        self.assertTrue(recovered.camera_mirror)
        with av.open(str(result.camera)) as media:
            # The overlay raw track remains editable despite a mirrored preview.
            frame = next(media.decode(video=0)).to_ndarray(format="rgb24")
            self.assertGreater(frame[80,25,0],150)
        self.assertAlmostEqual(recovered.duration,result.duration,delta=.001)
        print("synthetic sync",result.fps,result.duration,rec.elapsed,len(rows),"events",result.warnings)

    def test_camera_microphone_follow_slices(self):
        rec = Recorder(CaptureConfig(self.path, mode="camera", target_id="studio", microphone=""))
        self.assertIsNone(rec.microphone_window())
        rec.start()
        try:
            window = rec.microphone_window()
            self.assertIsNotNone(window)
            sleep(1.07)
            token, rate, parts = window.snapshot()
            self.assertEqual(rate, 48000)
            self.assertEqual(parts[0].shape[1], 1)
            self.assertIsNone(window.snapshot(token))
            rec.pause()
            sleep(.10)
            self.assertIsNone(window.snapshot())
            self.assertNotEqual(window.epoch, token[0])
            self.assertIsNone(rec.microphone_window())
            rec.resume()
            replacement = rec.microphone_window()
            self.assertTrue(window.closed)
        finally:
            rec.stop()
        self.assertTrue(replacement.closed)
        self.assertIsNone(replacement.snapshot())

    def test_overlay_content_and_recovery(self):
        class Pillars(Pattern):
            def __init__(self,*args):
                super().__init__(*args)
                if self.mode == "camera":
                    self.data[:,:40] = 0
                    self.data[:,-40:] = 0
        cfg = CaptureConfig(self.path, mode="device",target_id="card",camera="face",cursor=False)
        with patch.object(recording, "VideoInput", Pillars):
            rec = Recorder(cfg)
            rec.start()
            sleep(.52)
            take = rec.stop()
        np.testing.assert_allclose(take.camera_crop, [41/320,0,238/320,1])
        self.assertEqual(recover_recording(self.path).camera_crop,take.camera_crop)
        with av.open(str(take.camera)) as media:
            image = next(media.decode(video=0))
            self.assertEqual(image.width,320)

    def test_camera_only_keeps_raw_pixels_and_editable_style(self):
        # Pattern is red on the left and green on the right, without any
        # connection to the display, input devices or an actual camera.
        cfg=CaptureConfig(self.path,mode="camera",target_id="studio",cursor=False,
                          camera_mirror=True,camera_beauty=.2,camera_whitening=.4)
        rec=Recorder(cfg)
        rec.start()
        try:
            deadline=monotonic()+4
            preview=None
            while preview is None and monotonic()<deadline:
                sleep(.03)
                preview=rec.camera_frame()
        finally:
            take=rec.stop()
        self.assertIsNotNone(preview)
        self.assertGreater(preview[90,45,1],100)
        self.assertGreater(preview[90,275,0],100)
        for result in (take,recover_recording(self.path)):
            self.assertEqual(result.source_kind,"camera")
            self.assertIsNone(result.camera)
            self.assertTrue(result.camera_mirror)
            self.assertEqual((result.camera_beauty,result.camera_whitening),(.2,.4))
        with av.open(str(take.screen)) as media:
            pixels=next(media.decode(video=0)).to_ndarray(format="rgb24")
            self.assertGreater(pixels[90,45,0],100)
            self.assertGreater(pixels[90,275,1],100)

    def test_immediate_stop_and_existing_project(self):
        cfg = CaptureConfig(self.path, mode="device", target_id="capture-card")
        rec = Recorder(cfg)
        rec.start()
        rec.pause()
        result = rec.stop()
        self.assertIsNone(result.pointer)
        self.assertEqual(result.screen.name,"device-0001.mov")
        self.assertGreater(result.duration,0)
        with self.assertRaises(CaptureError):
            Recorder(cfg).start()
        self.assertTrue(result.screen.stat().st_size>0)
        manifest = self.path/"recovery"/"manifest.json"
        data = json.loads(manifest.read_text("utf8"))
        data["screenFile"] = "../media/screen.mp4"
        manifest.write_text(json.dumps(data),encoding="utf8")
        with self.assertRaises(CaptureError):
            recover_recording(self.path)

    def test_main_source_lost_saves_prefix(self):
        class Vanish(Pattern):
            def read(self):
                if self.n >= 6:
                    raise CaptureError("测试窗口关闭")
                return super().read()
        with patch.object(recording,"VideoInput",Vanish):
            rec = Recorder(CaptureConfig(self.path, cursor=False))
            rec.start()
            deadline = monotonic() + 3
            while not rec.error and monotonic()<deadline:
                sleep(.01)
            self.assertIn("测试窗口关闭",rec.error or "")
            got = rec.stop()
            self.assertGreater(got.duration, .01)
            self.assertTrue(got.warnings)
            self.assertTrue(recover_recording(self.path).warnings)

    def test_start_rejects_audio_failure(self):
        with patch.object(recording,"AudioInput",side_effect=CaptureError("设备拒绝访问")):
            rec = Recorder(CaptureConfig(self.path,system_audio=True))
            with self.assertRaisesRegex(CaptureError,"设备拒绝访问"):
                rec.start()
            self.assertFalse(any(t.is_alive() for t in rec._threads))
            self.assertEqual(rec.state,"failed")

    def test_capture_card_exact_container(self):
        target="{4aa727ea-59a3-4ff0-b121-cf6dca71b327}"
        other="{d9de452e-6405-43dd-b7d1-2eaa022b3857}"
        inputs=[("USB Input",target.upper(),False),("Microphone",other,True)]
        self.assertEqual(_paired_ids(target,inputs,""),("USB Input","Microphone"))
        self.assertEqual(_paired_ids(target,inputs,None),("USB Input",None))
        self.assertEqual(_paired_ids(target,inputs,"microphone"),("USB Input","Microphone"))
        for unsafe in ("not-a-guid","",None,"{00000000-0000-0000-0000-000000000000}",
                       "{00000000-0000-0000-ffff-ffffffffffff}"):
            with self.assertRaises(CaptureError):
                _paired_ids(unsafe,[("Unrelated input",unsafe,True)],None)
        for endpoints,mic in ((inputs[1:],None),(inputs,"USB INPUT"),(inputs,"unknown"),
                              (inputs+[("Second identical name",target,False)],None),
                              ([("USB Input",target,True)],"")):
            with self.assertRaises(CaptureError):
                _paired_ids(target,endpoints,mic)

    def test_capture_card_no_fallback(self):
        cfg=CaptureConfig(self.path,mode="device",target_id="one",system_audio=True,microphone="")
        with patch.object(recording,"device_audio",side_effect=CaptureError("未找到设备声音")), \
             patch.object(recording,"AudioInput") as audio,patch.object(recording,"VideoInput") as video:
            with self.assertRaisesRegex(CaptureError,"未找到设备声音"):
                Recorder(cfg).start()
            audio.assert_not_called()
            video.assert_not_called()
            self.assertFalse(self.path.exists())
        with patch.object(recording,"device_audio",return_value=("",None)), \
             patch.object(recording,"AudioInput") as audio:
            with self.assertRaises(CaptureError):
                Recorder(cfg).start()
            audio.assert_not_called()

    def test_capture_card_and_microphone(self):
        opened=[]
        def create(loopback,device,pid):
            opened.append((loopback,device,pid))
            tone=Tone(device=="card",device,pid)
            # The fixture repeats 10 ms packets. Use a whole number of cycles
            # per packet so its FFT is independent of the first packet's phase.
            tone.freq=400 if device=="card" else 800
            tone.samples[:]=(.4*np.sin(np.arange(480)*2*np.pi*tone.freq/tone.rate))[:,None]
            return tone
        cfg=CaptureConfig(self.path,mode="device",target_id="one",system_audio=True,microphone="")
        with patch.object(recording,"device_audio",return_value=("card","mic")) as resolve, \
             patch.object(recording,"AudioInput",side_effect=create):
            rec=Recorder(cfg)
            rec.start()
            try:
                sleep(.35)
            finally:
                result=rec.stop()
            resolve.assert_called_once_with("one","")
            self.assertCountEqual(opened,[(False,"card",0),(False,"mic",0)])
            for path,frequency in [(result.system_audio,400),(result.microphone,800)]:
                with av.open(str(path)) as wav:
                    samples=np.hstack([f.to_ndarray() for f in wav.decode(audio=0)])[0]
                    peak=np.argmax(np.abs(np.fft.rfft(samples)))*48000/len(samples)
                    self.assertAlmostEqual(peak,frequency,delta=4.)

    @unittest.skipUnless(sys.platform=="win32","native Windows metadata check")
    def test_native_invalid_card(self):
        # A nonexistent symbolic link is rejected without opening an endpoint.
        with self.assertRaisesRegex(CaptureError,"无法识别采集设备"):
            device_audio("DogSC-synthetic-nonexistent-interface",None)

    def test_pointer_mapping_and_privacy(self):
        self.assertEqual(_pointer.normalize((-270,100),(-320,50,100,100),(320,180)),(.5,.5))
        self.assertIsNone(_pointer.normalize((340,-55),(-320,50,100,100),(320,180)))
        text=StringIO()
        track=_pointer.PointerLog(text)
        track.push(0,None)
        track.push(.02,((.2,.3),"system.arrow",False,False))
        track.push(.04,((.2,.3),"system.arrow",False,True))
        track.push(.06,None)
        track.push(.10,None)
        rows=[json.loads(line) for line in text.getvalue().splitlines()]
        self.assertEqual([r["kind"] for r in rows],["move","rightClick","move"])
        self.assertEqual(rows[-1]["cursorAssetID"],"system.hidden")
        self.assertEqual(rows[-1]["location"],rows[0]["location"])

    def test_region_coordinates_and_cross_display_rejection(self):
        displays=[Device("1","primary",(0,0,1920,1080),True),
                  Device("2","left",(-2560,-200,2560,1440))]
        with patch.object(devices,"list_displays",return_value=displays):
            cfg=CaptureConfig(self.path, mode="region",region=(-2500,-40,1920,1080))
            d, crop = devices.resolve_desktop(cfg)
            self.assertEqual(d.id,"2")
            self.assertEqual(crop,(60,160,1920,1080))
            cfg.region=(-20,50,70,60)
            with self.assertRaises(CaptureError):
                devices.resolve_desktop(cfg)


if __name__ == "__main__":
    unittest.main(verbosity=2)
