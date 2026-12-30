"""Synthetic window and monitor selection races. No desktop or devices."""
from __future__ import annotations

from contextlib import ExitStack, nullcontext
from dataclasses import replace
import json
from pathlib import Path
import sys
import tempfile
import threading
from time import monotonic, sleep
import unittest
from unittest.mock import Mock, patch

import av
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from capture import CaptureConfig, CaptureError, Device, Recorder, recover_recording
from capture import devices, recording, _native, _pointer
from capture._clock import ticks
from capture._native import VideoSample


class DisplayTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.selected = Device("15", "Selected", (-500, -45, 320, 180), True,
                               display_name=r"\\.\DISPLAY3")
        self.other = replace(self.selected, display_name=r"\\.\DISPLAY7")
        self.config = CaptureConfig(self.root / "Test.dogscproject", mode="display", cursor=False,
                                    target_id="15", display_name=self.selected.display_name,
                                    display_rect=self.selected.rect)
        self.monitors = stack.enter_context(patch.object(devices, "list_displays",
                                                        return_value=[self.selected]))
        self.current = stack.enter_context(patch.object(devices, "_monitor", return_value=self.selected))
        for module, name in ((recording, "apartment"), (recording, "physical_pixels"),
                             (devices, "physical_pixels")):
            stack.enter_context(patch.object(module, name, nullcontext))
        self.source = stack.enter_context(patch.object(recording, "VideoInput",
                                                       side_effect=AssertionError("No real input")))
        self.audio = stack.enter_context(patch.object(recording, "AudioInput",
                                                      side_effect=AssertionError("No audio")))
        self.pointer = stack.enter_context(patch.object(_pointer, "record",
                                                        side_effect=AssertionError("No input events")))

    def tearDown(self):
        self.audio.assert_not_called()
        self.pointer.assert_not_called()

    def test_confirmed_window_owner_reaches_wgc_and_cannot_fall_back(self):
        hwnd, pid = 0x102030405, 0x80304050
        device = Device(str(hwnd), "TestSurface", (10, 20, 640, 360), pid=pid)
        cfg = CaptureConfig(self.config.folder, mode="window", target_id=str(hwnd),
                            window_pid=pid, cursor=False)
        self.source.side_effect = CaptureError("窗口已关闭")
        with patch.object(devices, "_window_device", return_value=device), \
             self.assertRaisesRegex(CaptureError, "窗口已关闭"):
            Recorder(cfg).start()
        self.assertEqual(self.source.call_args.kwargs, {"window_pid": pid})
        self.assertEqual(self.source.call_args.args[:3], ("window", str(hwnd), (0, 0, 0, 0)))
        self.assertEqual(list((cfg.folder / "media").iterdir()), [])
        api = Mock(spec=["dc_screen_open", "dc_screen_read", "dc_screen_close",
                         "dc_window_open_confirmed", "dc_error"])
        api.dc_window_open_confirmed.return_value = -2147023496
        api.dc_error.return_value = "所选窗口已关闭"
        with patch.object(_native, "library", return_value=api):
            with self.assertRaisesRegex(CaptureError, "所选窗口已关闭"):
                _native.VideoInput(*self.source.call_args.args, **self.source.call_args.kwargs)
            self.assertEqual(api.dc_window_open_confirmed.call_args.args[:2], (hwnd, pid))
            del api.dc_window_open_confirmed
            with self.assertRaisesRegex(CaptureError, "版本不匹配"):
                _native.VideoInput(*self.source.call_args.args, window_pid=pid)
            api.dc_screen_open.assert_not_called()
            api.dc_screen_open.return_value = 0
            with _native.VideoInput(*self.source.call_args.args):
                self.assertEqual(api.dc_screen_open.call_args.args[:2], (hwnd, True))

    def test_window_owner_must_fit_exactly_in_a_dword(self):
        cfg = CaptureConfig(self.config.folder, mode="window", target_id="7", cursor=False)
        for pid in (-1, True, "7", 1 << 32, 2**32 + 8, None):
            with self.subTest(pid=pid), self.assertRaises(CaptureError):
                replace(cfg, window_pid=pid).validate()
        with self.assertRaises(CaptureError):
            replace(self.config, window_pid=7).validate()
        for pid in (0, 1, 0xFFFFFFFF):
            replace(cfg, window_pid=pid).validate()
        self.source.assert_not_called()

    def test_region_revalidates_display_and_preserves_negative_origin(self):
        cfg = replace(self.config, mode="region", region=(-492, -43, 300, 170))
        self.assertEqual(devices.resolve_desktop(cfg), (self.selected, (8, 2, 300, 170)))
        self.assertEqual(devices.resolve_desktop(replace(cfg, display_name=cfg.display_name.lower())),
                         (self.selected, (8, 2, 300, 170)))
        for item in (self.other, replace(self.selected, id="16"),
                     replace(self.selected, rect=(-499, -45, 320, 180)),
                     replace(self.selected, rect=(-500, -45, 321, 180))):
            self.monitors.return_value = [item]
            with self.subTest(device=item), self.assertRaisesRegex(CaptureError, "显示器不可用"):
                Recorder(cfg).start()
        self.monitors.return_value = [self.selected]
        with self.assertRaisesRegex(CaptureError, "同一块屏幕"):
            Recorder(replace(cfg, region=(-492, -43, 314, 170))).start()
        self.source.assert_not_called()
        self.assertFalse(cfg.folder.exists())

    def test_monitor_reused_after_reservation_rejected_before_input(self):
        self.current.return_value = self.other
        with self.assertRaisesRegex(CaptureError, "显示器不可用"):
            Recorder(self.config).start()
        self.source.assert_not_called()
        self.current.assert_called_once_with(15)
        self.assertEqual(list((self.config.folder / "media").iterdir()), [])

    def test_monitor_removed_mid_sample_never_writes_replacement_pixels(self):
        switch = threading.Event()
        current = self.current
        other = self.other

        def stream():
            data = np.zeros((180, 320, 4), np.uint8)
            if switch.is_set():
                current.return_value = other
                data[:, :, 0] = 240
            else:
                data[:, :, 2] = 210
            return VideoSample(data, 320, 180, "bgra", ticks())

        self.source.side_effect = None
        self.source.return_value.__enter__.return_value.read.side_effect = stream
        recorder = Recorder(self.config)
        recorder.start()
        try:
            sleep(.17)
            recorder.pause()
            paused_at = recorder.elapsed
            sleep(.08)
            self.assertEqual(recorder.elapsed, paused_at)
            recorder.resume()
            sleep(.09)
            switch.set()
            deadline = monotonic() + 3.
            while not recorder.error and monotonic() < deadline:
                sleep(.015)
            self.assertIn("显示器不可用", recorder.error or "")
        finally:
            take = recorder.stop()
        self.assertIn(recorder.error, take.warnings)
        self.assertEqual(take.source_kind, "display")
        self.assertIsNone(take.pointer)
        with av.open(str(take.screen)) as video:
            colors = [f.to_ndarray(format="rgb24").mean(axis=(0, 1)) for f in video.decode(video=0)]
        self.assertGreater(len(colors), 1)
        self.assertTrue(all(r > 150 and b < 30 for r, g, b in colors))
        self.assertAlmostEqual(take.duration, len(colors) / self.config.fps)
        manifest = json.loads((self.config.folder / "recovery" / "manifest.json").read_text("utf-8"))
        self.assertEqual(manifest["state"], "failed")
        self.assertNotIn("DISPLAY3", str(manifest))
        recovered = recover_recording(self.config.folder)
        self.assertAlmostEqual(recovered.duration, take.duration, delta=1 / take.fps)
        self.assertEqual(recovered.source_kind, "display")
        self.assertEqual(self.monitors.call_count, 1)

    def test_disconnected_while_paused_rejects_before_next_read(self):
        data = np.zeros((180, 320, 4), np.uint8)
        self.source.side_effect = None
        read = self.source.return_value.__enter__.return_value.read
        read.side_effect = lambda: VideoSample(data, 320, 180, "bgra", ticks())
        recorder = Recorder(self.config)
        recorder.start()
        try:
            sleep(.12)
            recorder.pause()
            sleep(.08)
            reads = read.call_count
            self.current.return_value = None
            recorder.resume()
            deadline = monotonic() + 3.
            while not recorder.error and monotonic() < deadline:
                sleep(.015)
            self.assertIn("显示器不可用", recorder.error or "")
            self.assertEqual(read.call_count, reads)
        finally:
            recorder.stop()
