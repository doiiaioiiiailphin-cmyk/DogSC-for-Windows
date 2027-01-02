"""Synthetic media tests. No monitor, user input, camera or microphone is opened."""
from __future__ import annotations

import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

import av
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from capture._clock import TICKS, Timeline
from capture._media import VideoWriter, AudioWriter, camera_rgb, fit_rect
from capture._native import VideoSample, AudioSample
from capture.model import CaptureConfig, CaptureError
from capture.beauty import FaceTracker, _load_detector, beautify
from capture.framing import CameraFraming, detect_bounds, stable_crop, valid_crop


def image(w=320, h=180, value=192):
    pixels = np.zeros((h, w, 4), np.uint8)
    pixels[:, :w//2, 1] = value
    pixels[:, w//2:, 2] = value
    return VideoSample(pixels, w, h, "bgra", 0)


class CaptureMediaTests(unittest.TestCase):
    def setUp(self):
        scratch = Path(__file__).parents[1]/"capture"/".build"
        scratch.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix="DogSC_capture_", dir=scratch)
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name) / "音画同步 ✓"
        self.folder.mkdir()

    def test_source_shape_and_pointer_fit(self):
        self.assertEqual(CaptureConfig(self.folder).output_size(5120, 2880), (4096, 2304))
        self.assertEqual(CaptureConfig(self.folder, resolution="1080p").output_size(2160, 3840), (1080, 1920))
        self.assertEqual(CaptureConfig(self.folder).output_size(327, 193), (326, 192))
        self.assertEqual(fit_rect((300, 300), (320, 180)), (70, 0, 180, 180))
        with self.assertRaises(CaptureError):
            CaptureConfig(self.folder, mode="region", region=(0,0,-1,5)).validate()

    def test_clock_splits_queued_packets(self):
        clock = Timeline()
        clock.start(100)
        clock.pause(210)
        clock.pause(220)
        clock.resume(300)
        clock.resume(320)
        clock.pause(330)
        clock.resume(340)
        clock.stop(360)
        self.assertEqual(clock.slices(0, 400), [(100, 210, 0), (300, 330, 110), (340, 360, 140)])
        self.assertEqual(clock.slices(200, 310), [(200, 210, 100), (300, 310, 110)])
        self.assertEqual(clock.slices(210, 300), [])
        self.assertEqual(clock.snapshot(), (160, None))

    def test_video(self):
        for codec, expected, suffix in [("h264","h264",".mp4"), ("hevc","hevc",".mp4"), ("prores","prores",".mov")]:
            with self.subTest(codec=codec):
                path = self.folder / (codec + suffix)
                writer = VideoWriter(path, 320, 180, CaptureConfig(self.folder, codec=codec, fps=30))
                try:
                    for k in range(45):
                        writer.advance(k+1, image(320,180) if k<23 else image(160,160))
                finally:
                    writer.close()
                with av.open(str(path)) as movie:
                    stream = movie.streams.video[0]
                    self.assertEqual(stream.codec_context.name, expected)
                    frames = list(movie.decode(video=0))
                    self.assertEqual(len(frames), 45)
                    self.assertLess(abs(movie.duration / 1e6 - 1.5), .01)
                    self.assertAlmostEqual(frames[0].time, 0., places=4)
                    self.assertAlmostEqual(frames[-1].time, 44/30, places=4)
                    a, b = [frame.to_ndarray(format="rgb24") for frame in (frames[0], frames[-1])]
                    self.assertGreater(a[85, 10, 1], 150)
                    self.assertLess(b[85, 10].max(), 10)
                    self.assertGreater(b[85, 85, 1], 150)
                    self.assertGreater(b[85, 212, 0], 150)
                print(codec, writer.encoder, path.stat().st_size)
                with self.assertRaises(FileExistsError):
                    VideoWriter(path, 320, 180, CaptureConfig(self.folder))

    def test_camera(self):
        a = camera_rgb(image(), True, 0.)
        self.assertEqual(a.shape, (180, 320, 3))
        np.testing.assert_equal(a[90, 250], [0,192,0])
        b = camera_rgb(image(), True, .8)
        self.assertEqual(b.shape, a.shape)
        sample = image()
        sample.pixels[:, :, :3] = [95, 135, 185]
        unmodified = camera_rgb(sample, False, 0.)
        bright = camera_rgb(sample, False, 0., 1.)
        np.testing.assert_array_equal(bright,unmodified)  # solid swatch, no face
        np.testing.assert_equal(camera_rgb(sample, False, 1., 0.), unmodified)
        nv12 = np.zeros((180, 160), np.uint8)
        nv12[:120] = 16
        nv12[120:] = 128
        raw = VideoSample(nv12, 160, 120, "nv12", 0)
        self.assertEqual(camera_rgb(raw, False, 0).max(), 0)
        writer = VideoWriter(self.folder/"camera.mov", 160, 120, CaptureConfig(self.folder), camera=True)
        try:
            writer.advance(1,raw)
            writer.advance(2,None)
        finally:
            writer.close()

    def test_face_protection_and_tracking(self):
        self.assertFalse(_load_detector().empty())
        source = np.full((180,320,3),[185,135,95],np.uint8)
        source[::2,90:150] += 16
        original = source.copy()
        tracker = FaceTracker()
        with patch("capture.beauty._detect", return_value=((80,10,160,160),)) as detect:
            smooth = beautify(source,1.,tracker=tracker)
            white = beautify(source,0.,1.,tracker=tracker)
            self.assertEqual(detect.call_count,1)
            self.assertGreater(int(white[95,120,0]),int(source[95,120,0])+8)
            self.assertLess(smooth[91:111,110:134,0].std(),source[91:111,110:134,0].std()*.4)
            for x,y in ((128,70),(192,70),(160,132),(20,55)):
                np.testing.assert_equal(white[y,x],source[y,x])
                np.testing.assert_equal(smooth[y,x],source[y,x])
            np.testing.assert_equal(original,source)
            # A scene cut clears stale detections without waiting for the cadence.
            detect.return_value = ()
            dark = original//4
            self.assertIs(beautify(dark,1.,tracker=tracker),dark)
            self.assertEqual(detect.call_count,2)

    def test_camera_bars(self):
        full = np.full((180,320),155,np.uint8)
        self.assertIsNone(detect_bounds(full))
        self.assertIsNone(detect_bounds(full*0))
        full[:30] = full[-30:] = 0
        crop = detect_bounds(full)
        np.testing.assert_allclose(crop,[0,31/180,1,118/180])
        self.assertIsNone(stable_crop([None,crop,None]))
        self.assertEqual(stable_crop([crop,crop,(.1,0,.8,1),None]),crop)
        self.assertIsNone(valid_crop([.4,0,1,.5]))
        self.assertIsNone(valid_crop([False,0,.4,.5]))
        gray = np.full((640,360),100,np.uint8)
        gray[210:430,::2] = 115
        np.testing.assert_allclose(detect_bounds(gray),[0,211/640,1,218/640])
        for fmt in ("yuv420p","yuv422p10le"):
            frame = av.VideoFrame.from_ndarray(full,format="gray").reformat(format=fmt)
            framing = CameraFraming()
            for i in range(250):
                framing.observe(frame,i/5)
            np.testing.assert_allclose(framing.crop,crop)
            self.assertLessEqual(len(framing._samples),24)

    def test_sub_jitter_resume_reanchors_both_tracks(self):
        clock = Timeline()
        clock.start(TICKS)
        clock.pause(2*TICKS)
        clock.resume(4*TICKS)
        clock.stop(5*TICKS)
        for channels, rate in ((1, 44100), (2, 48000)):
            with self.subTest(channels=channels):
                out = AudioWriter(self.folder/f"seam-{channels}.m4a", rate, channels)
                data = np.zeros((rate, channels), np.float32)
                try:
                    # A short packet before pause used to shift all following
                    # data by 32 samples, within the normal jitter tolerance.
                    out.consume(AudioSample(data[:-32], TICKS, False), clock)
                    out.consume(AudioSample(data, 4*TICKS, False), clock)
                    self.assertEqual(out.count, 2*rate)
                finally:
                    out.close()

    def test_aac_cut_and_silence(self):
        for channels, rate in ((1, 44100), (2,48000)):
            with self.subTest(channels=channels):
                path = self.folder / f"audio-{channels}.m4a"
                clock = Timeline()
                clock.start(TICKS)
                clock.pause(2*TICKS)
                clock.resume(4*TICKS)
                clock.stop(5*TICKS)
                out = AudioWriter(path, rate, channels)
                signal = (np.sin(2*np.pi*440*np.arange(5*rate)/rate)*.4).astype(np.float32)
                signal = np.repeat(signal[:,None],channels,axis=1)
                # Deliberately present pre-start and pause-time samples at
                # a different level to catch leaking audio at either boundary.
                signal[:rate] *= 0
                signal[2*rate:4*rate] *= 0
                try:
                    out.consume(AudioSample(signal[:5*rate//2], 0, False),clock)
                    self.assertEqual(out.count, rate)
                    out.consume(AudioSample(signal[5*rate//2:9*rate//2], 5*TICKS//2, True),clock)
                    self.assertEqual(out.count, round(1.5*rate))
                    out.pad(2*rate)
                finally:
                    out.close()
                with av.open(str(path)) as media:
                    samples = np.hstack([a.to_ndarray() for a in media.decode(audio=0)])
                    self.assertAlmostEqual(media.duration/1e6, 2, delta=.0001)
                    self.assertGreater(np.abs(samples[:, :480]).mean(), .20)
                    self.assertGreater(np.abs(samples[:, int(rate*.2):int(rate*1.4)]).mean(), .20)
                    self.assertLess(np.abs(samples[:, int(rate*1.6):]).mean(), .004)
                    print("audio", rate, samples.shape, media.duration)


if __name__ == "__main__":
    unittest.main(verbosity=2)
