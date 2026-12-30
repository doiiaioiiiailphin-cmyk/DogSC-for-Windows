"""Synthetic camera capability tests. This module never opens a device."""
from __future__ import annotations

from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0,str(ROOT))
from capture import _native, preview


class PreviewFormatTests(unittest.TestCase):
    def test_snapshot_of_open_reader_deduplicates_orientations_and_sorts(self):
        sizes = [(1280,720),(720,1280),(1080,1920),(3840,2160),(4096,2160),
                 (1280,720),(1920,1080),(640,480),(768,400),(0,480),(1921,1080)]
        calls=[]
        def read(handle, output, capacity, count):
            calls.append((handle,capacity))
            count._obj.value=len(sizes)
            if capacity:
                for index,(width,height) in enumerate(sizes):
                    output[2*index]=width
                    output[2*index+1]=height
            return 0
        stream=_native.VideoInput.__new__(_native.VideoInput)
        stream.camera,stream.handle=True,8
        stream.dll=SimpleNamespace(dc_camera_sizes=read)
        expected=((4096,2160),(3840,2160),(1920,1080),(1280,720),(768,400),(640,480))
        self.assertEqual(stream.camera_resolutions(),expected)
        self.assertEqual(calls,[(8,0),(8,len(sizes))])
        stream.camera=False
        self.assertFalse(stream.camera_resolutions())
        stream.camera=True
        stream.handle=None
        self.assertFalse(stream.camera_resolutions())
        self.assertEqual(len(calls),2)
        stream.handle=8
        stream.dll=SimpleNamespace()
        self.assertFalse(stream.camera_resolutions())
        self.assertEqual(stream.camera_duration(),0)

    def test_capture_format_uses_auto_or_preferred_reader_for_one_source(self):
        calls=[]
        def acquire(kind):
            def open_mock(device,width,height,rate,handle):
                calls.append((kind,device,width,height,rate))
                handle._obj.value=46
                return 0
            return open_mock
        lib=SimpleNamespace(dc_camera_open=acquire("auto"),dc_camera_open_preferred=acquire("requested"),
                            dc_camera_read=lambda *_:1,dc_camera_close=lambda *_:None,
                            dc_camera_duration=lambda handle:333333)
        with patch.object(_native,"library",return_value=lib):
            for size in (None,(1920,1080),(320,240)):
                with _native.VideoInput("camera","unit",(0,0,0,0),60,size) as stream:
                    self.assertEqual(stream.camera_duration(),333333)
        self.assertEqual(calls,[("auto","unit",1920,1080,60),("requested","unit",1920,1080,60),
                                ("requested","unit",320,240,60)])

    def test_sample_rate_observes_rolling_window_and_throttles_changes(self):
        cadence=preview._CameraCadence()
        def frame(n,w=1280,h=720):
            return SimpleNamespace(ticks=n,width=w,height=h)
        for i in range(7):
            self.assertIsNone(cadence.observe(frame(i*400000),0))
        self.assertEqual(cadence.observe(frame(7*400000),0),(1280,720,25.))
        # A differing rate does not change the caption more than once per second.
        for i in range(1,40):
            self.assertEqual(cadence.observe(frame(7*400000+i*250000),0),(1280,720,25.))
        self.assertEqual(len(cadence.times),31)
        self.assertEqual(cadence.observe(frame(7*400000+10000000),0),(1280,720,40.))
        self.assertEqual(cadence.observe(frame(7*400000+10250000,720,1280),0),(720,1280,40.))
        # Use duration on the first actual sample when MF reports one.
        self.assertEqual(preview._CameraCadence().observe(frame(1),333667),(1280,720,30.0))

    def test_camera_preview_publishes_metadata_from_the_same_reader_and_clears(self):
        session=preview.CameraPreview("unit",resolution=(800,600))
        sample=SimpleNamespace(width=600,height=800,ticks=12345)
        class Reader:
            def __enter__(self): return self
            def __exit__(self,*args): pass
            def camera_resolutions(self): return ((800,600),(640,480))
            def camera_duration(self): return 200000
            def read(self):
                if session.frame() is not None:
                    session._cancel.set()
                    return None
                return sample
        with patch.object(preview,"VideoInput",return_value=Reader()) as start, \
             patch.object(preview,"FaceTracker",return_value=object()), \
             patch.object(preview,"camera_rgb",return_value=object()):
            session._run()
        start.assert_called_once_with("camera","unit",(0,0,0,0),30,(800,600))
        self.assertEqual(session.available_resolutions,((800,600),(640,480)))
        self.assertEqual(session.runtime_format,(600,800,50.))
        self.assertIsNotNone(session.frame())
        session.stop()
        self.assertIsNone(session.frame())
        self.assertIsNone(session.runtime_format)
        self.assertFalse(session.available_resolutions)

    def test_cancelled_preview_discards_late_formats_packets_and_frames(self):
        sample = SimpleNamespace(width=1280,height=720,ticks=1,samples=object())
        for stage in ("sizes", "read", "filter", "meter"):
            session = preview.MicMeter("unit") if stage=="meter" else preview.CameraPreview("unit")
            # Simulate an outstanding driver call returning after cleanup.
            def late(where, value):
                if stage==where:
                    session.stop()
                return value
            class Reader:
                def __enter__(self): return self
                def __exit__(self,*args): pass
                def camera_resolutions(self): return late("sizes", ((1280,720),))
                def camera_duration(self): return 333333
                def read(self): return late("read", sample)
            with self.subTest(stage=stage), patch.object(preview,"VideoInput",return_value=Reader()), \
                 patch.object(preview,"AudioInput",return_value=Reader()), \
                 patch.object(preview,"FaceTracker",return_value=object()), \
                 patch.object(preview,"peak",side_effect=lambda *_:late("meter", .85)), \
                 patch.object(preview,"camera_rgb",side_effect=lambda *_,**kw:late("filter",object())):
                session._run()
                if stage=="meter":
                    self.assertEqual(session.mic_level, 0.)
                else:
                    self.assertIsNone(session.runtime_format)
                    self.assertIsNone(session.frame())
                    self.assertFalse(session.available_resolutions)
