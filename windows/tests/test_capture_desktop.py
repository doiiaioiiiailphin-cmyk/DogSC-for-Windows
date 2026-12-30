"""Synthetic desktop, encoder and recovery tests. No desktop or input capture.

Only the ABI presence test loads DogCapture.dll. All screen and geometry
providers in the recording tests are explicit in-memory fakes.
"""
from __future__ import annotations

from contextlib import ExitStack, nullcontext
from pathlib import Path
import os
import sys
import tempfile
from threading import current_thread
from time import monotonic, sleep
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

import av
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from capture import CaptureConfig, CaptureError, Device, Recorder, recover_recording
from capture import _desktop as desk, recording
from capture._clock import ticks
from capture._native import VideoSample

FULL = Device("329", "Synthetic monitor", (-1440,-220,1440,900))
CROP = (440,40,320,180)
VIEW = (-1000,-180,320,180)
TRAY = (2,0,140,320,180)
ICON = (1,14,14,102,104)
WINDOW = (0,58,40,220,165)
POPUP = (0,246,104,312,172)
SCENE = (POPUP,TRAY,WINDOW,ICON)
BASE = (50,95,162,255)
RED = (10,20,245,255)
GREEN = (20,245,20,255)
BLUE = (252,33,12,255)
GOLD = (10,208,235,255)


def sample():
    # Deliberately noncontiguous, read-only WGC-like mapped memory.
    data = np.empty((180,336,4),dtype=np.uint8)
    data[:] = BASE
    data[:,320:] = (199,166,77,255)
    data[14:104,14:102] = RED
    data[40:165,58:220] = BLUE
    data[140:180,:320] = GREEN
    data[104:172,246:312] = GOLD
    data.setflags(write=False)
    return VideoSample(data[:,:320],320,180,"bgra",ticks())


class PlaceholderScreen:
    def __init__(self, mode, target, crop, fps, camera_size):
        assert mode in ("display","region","window")
        self.sample = sample()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def read(self):
        return self.sample._replace(ticks=ticks())


class SelectionTests(unittest.TestCase):
    def test_regions_preserve_foreground_z_order_and_input(self):
        frame = sample()
        original = frame.pixels.copy()
        for icons,tray in [(False,False),(True,False),(False,True),(True,True)]:
            plan = desk._Plan(320,180,SCENE,icons,tray)
            result = plan.apply(frame)
            self.assertEqual(result.ticks,frame.ticks)
            expected = original.copy()
            if icons:
                expected[14:104,14:102] = BASE
                expected[40:104,58:102] = BLUE
            if tray:
                expected[140:180] = BASE
                expected[140:172,246:312] = GOLD
            np.testing.assert_array_equal(result.pixels,expected)
            np.testing.assert_array_equal(frame.pixels,original)
            if not icons and not tray:
                self.assertIs(result,frame)
            else:
                self.assertFalse(np.shares_memory(result.pixels,frame.pixels))

    def test_opaque_fallback_cannot_sample_hidden_windows(self):
        frame=sample()
        result=desk._Plan(320,180,((2,0,0,320,180),),False,True).apply(frame)
        self.assertFalse(result.pixels[:,:,:3].any())
        self.assertTrue((result.pixels[:,:,3]==255).all())
        result=desk._Plan(320,180,((0,0,0,320,180),ICON,TRAY),True,True).apply(frame)
        self.assertIs(result,frame)

    def test_reject_unsafe_geometry_and_frame_size(self):
        for bad in ((0,0,0,321,24),(9,1,1,10,10),(2,-12,22,186,72),(1,0,12,140,12)):
            with self.assertRaises(CaptureError):
                desk._Plan(320,180,(bad,),True,True)
        with self.assertRaises(CaptureError):
            desk._Plan(320,180,((3,0,0,32,32),ICON),True,False)
        with patch.object(desk,"_Geometry") as source, desk.DesktopFilter(FULL,CROP) as gate:
            source.return_value.scan.return_value=SCENE
            gate.select((True,True,0))
            source.assert_called_once_with(FULL,VIEW)
            for bad in (sample()._replace(width=319),sample()._replace(format="nv12"),
                        sample()._replace(pixels=np.ones((180,320,4),np.float32))):
                with self.assertRaises(CaptureError):
                    gate.apply(bad)
        source.return_value.close.assert_called_once()

    def test_negative_origin_and_native_failure(self):
        # Exercise the bridge with a fake DLL that can return only rectangles.
        def query(handle, icons, tray, buf, cap, total):
            assert icons and tray
            total._obj.value = 2
            for row,spec in zip(buf,[(1,14,14,102,104),TRAY]):
                kind,l,t,r,b=spec
                row.kind=kind
                row.rect=desk._BOUNDS(l-1000,t-180,r-1000,b-180)
            return 0
        def acquire(monitor,bounds,viewport,ptr):
            self.assertEqual(list(bounds),[-1440,-220,0,680])
            self.assertEqual(list(viewport),[-1000,-180,-680,0])
            ptr._obj.value=1
            return 0
        dll=SimpleNamespace(dc_desktop_open=acquire,dc_desktop_layout=query,dc_desktop_close=MagicMock())
        with patch.object(desk,"_binding",return_value=dll):
            geo=desk._Geometry(FULL,VIEW)
            self.assertEqual(geo.scan(True,True),(ICON,TRAY))
            dll.dc_desktop_layout=lambda *args:-1
            with self.assertRaises(CaptureError):
                geo.scan(True,True)
            geo.close()
            self.assertFalse(geo.handle)

    def test_stale_frame_cannot_cross_enable_or_geometry_change(self):
        writer=SimpleNamespace(count=4,last="old pixels",advance=MagicMock())
        with patch.object(desk,"_Geometry") as maker, desk.DesktopFilter(FULL,CROP) as gate:
            gate.select((False,False,0))
            maker.assert_not_called()
            geo=maker.return_value
            geo.scan.return_value=SCENE
            queued=sample()
            gate.select((True,True,1))
            self.assertIsNone(gate.apply(queued))
            self.assertFalse(gate.advance(writer,7,gate.apply(None)))
            writer.advance.assert_not_called()
            geo.scan.return_value=(TRAY,ICON)
            stale=sample()
            self.assertIsNone(gate.apply(stale))
            self.assertIsNone(gate.apply(stale))
            result=gate.apply(sample())
            self.assertTrue(gate.advance(writer,7,result))
            self.assertIsNone(writer.last)
            writer.advance.assert_called_once_with(7,result)
            gate.select((False,False,2))
            geo.close.assert_called_once()
            self.assertIs(gate.apply(stale),stale)

    def test_moving_window_off_a_colour_sample_rejects_queued_frames(self):
        with patch.object(desk,"_Geometry") as maker, desk.DesktopFilter(FULL,CROP) as gate:
            source=maker.return_value
            # Only the row directly above the synthetic icon is covered.
            # Moving this test window never changes the icon mask itself.
            source.scan.return_value=((0,0,0,110,14),ICON)
            gate.select((True,False,1))
            self.assertIsNotNone(gate.apply(sample()))
            queued=sample()
            source.scan.return_value=(ICON,)
            self.assertIsNone(gate.apply(queued))
            self.assertIsNone(gate.apply(queued))
            self.assertIsNotNone(gate.apply(sample()))
            source.scan.return_value=((0,210,12,305,64),ICON)
            self.assertIsNotNone(gate.apply(sample()))

    def test_missing_frame_after_enable_is_not_accepted(self):
        with patch.object(desk,"_Geometry") as maker, desk.DesktopFilter(FULL,CROP) as gate:
            maker.return_value.scan.return_value=SCENE
            gate.select((True,False,1))
            with patch.object(desk,"monotonic",return_value=monotonic()+30):
                with self.assertRaises(CaptureError):
                    gate.apply(None)

    def test_scratch_is_scoped_to_active_mask_and_recording(self):
        with patch.object(desk,"_Geometry") as maker, desk.DesktopFilter(FULL,CROP) as gate:
            maker.return_value.scan.return_value=SCENE
            gate.select((True,True,1))
            first=gate.apply(sample()).pixels
            self.assertIs(gate.apply(sample()).pixels, first)
            gate.paused()
            self.assertIsNone(gate._output)
            gate.resumed()
            self.assertIsNot(gate.apply(sample()).pixels,first)
            gate.select((False,False,2))
            self.assertIsNone(gate._output)
            gate.select((True,True,3))
            gate.apply(sample())
        self.assertIsNone(gate._output)

    def test_unavailable_and_wrong_modes(self):
        for mode in ("camera","device","window"):
            config=CaptureConfig(ROOT,mode=mode,target_id="fixture",hide_desktop=True)
            with self.assertRaises(CaptureError):
                config.validate()
            self.assertFalse(Recorder(config).set_desktop_filter(hide_desktop=True,hide_taskbar=False))
        with patch.object(recording,"supports_desktop_filter",return_value=False), \
             patch.object(recording,"resolve_desktop") as request, \
             patch.object(recording,"VideoInput") as video:
            cfg=CaptureConfig(ROOT,hide_taskbar=True)
            with self.assertRaises(CaptureError):
                Recorder(cfg).start()
            request.assert_not_called()
            video.assert_not_called()

    @unittest.skipUnless(os.name=="nt" and (ROOT/"capture"/"DogCapture.dll").is_file(),"native DLL absent")
    def test_abi_without_enumerating(self):
        with patch.object(desk,"_Geometry",side_effect=AssertionError("no live inspection")):
            self.assertTrue(desk.supports_desktop_filter())


class FrameOutputTests(unittest.TestCase):
    def setUp(self):
        stack=ExitStack()
        self.addCleanup(stack.close)
        self.root=Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(patch.object(recording,"apartment",nullcontext))
        stack.enter_context(patch.object(recording,"VideoInput",PlaceholderScreen))
        stack.enter_context(patch.object(recording,"AudioInput",side_effect=AssertionError("no audio")))
        stack.enter_context(patch.object(recording,"resolve_desktop",return_value=(FULL,CROP)))
        stack.enter_context(patch.object(recording,"supports_desktop_filter",return_value=True))
        self.provider=stack.enter_context(patch.object(desk,"_Geometry"))
        self.geo=self.provider.return_value
        self.geo.scan.return_value=SCENE

    def recorder(self, **kwargs):
        return Recorder(CaptureConfig(self.root/"take",mode="region",target_id=FULL.id,region=VIEW,
                                      cursor=False,keyboard=False,**kwargs))

    def wait(self, fn):
        end=monotonic()+6
        while not fn() and monotonic()<end:
            sleep(.008)
        self.assertTrue(fn())

    def frames(self,result):
        self.assertIsNone(result.pointer)
        self.assertIsNone(result.microphone)
        with av.open(str(result.screen)) as container:
            frames=[frame.to_ndarray(format="bgra") for frame in container.decode(video=0)]
        self.assertTrue(frames)
        self.assertEqual(frames[0].shape,(180,320,4))
        return frames

    def colors(self,frame,icons=True,tray=True):
        for y,x,color in [(24,23,BASE if icons else RED),(158,30,BASE if tray else GREEN),
                          (65,78,BLUE),(152,271,GOLD)]:
            np.testing.assert_allclose(frame[y,x,:3],color[:3],atol=15)

    def test_real_encode_and_decode_every_filtered_frame(self):
        rec=self.recorder(hide_desktop=True,hide_taskbar=True)
        rec.start()
        try:
            self.wait(lambda:rec._video.count>=6)
        finally:
            result=rec.stop()
        self.assertFalse(rec.error)
        self.provider.assert_called_once_with(FULL,VIEW)
        self.geo.close.assert_called_once()
        for frame in self.frames(result):
            self.colors(frame)
        self.assertEqual(recover_recording(self.root/"take").screen,result.screen)

    def test_reconfigure_while_paused_and_live(self):
        rec=self.recorder()
        calls=[]
        def layout(*args):
            calls.append(current_thread().name)
            return SCENE
        self.geo.scan.side_effect=layout
        rec.start()
        try:
            self.wait(lambda:rec._video.count>=4)
            rec.pause()
            count=rec._video.count
            self.assertTrue(rec.set_desktop_filter(hide_desktop=True,hide_taskbar=True))
            sleep(.075)
            self.provider.assert_not_called()
            rec.resume()
            self.wait(lambda:rec._video.count>=count+6)
            self.assertTrue(rec.set_desktop_filter(hide_desktop=False,hide_taskbar=True))
            self.wait(lambda:rec._video.count>=count+12)
        finally:
            result=rec.stop()
        self.assertFalse(rec.error)
        frames=self.frames(result)
        self.colors(frames[0],False,False)
        self.colors(frames[count+2])
        self.colors(frames[-1],False,True)
        self.assertEqual(set(calls),{"DogSC-screen"})

    def test_initial_geometry_failure_stops_before_any_video(self):
        self.geo.scan.side_effect=CaptureError("geometry unavailable")
        rec=self.recorder(hide_desktop=True)
        with self.assertRaisesRegex(CaptureError,"geometry unavailable"), \
              patch.object(recording,"VideoInput",side_effect=AssertionError("source opened")):
            rec.start()
        self.assertFalse(list(self.root.rglob("*.mp4")))
        self.geo.close.assert_called_once()

    def test_geometry_loss_saves_only_filtered_prefix(self):
        self.geo.scan.side_effect=[SCENE]*8+[CaptureError("layout lost")]
        rec=self.recorder(hide_desktop=True,hide_taskbar=True)
        rec.start()
        self.wait(lambda:bool(rec.error))
        result=rec.stop()
        self.assertIn("layout lost",rec.error)
        self.assertTrue(result.warnings)
        for frame in self.frames(result):
            self.colors(frame)


if __name__=="__main__":
    unittest.main()
