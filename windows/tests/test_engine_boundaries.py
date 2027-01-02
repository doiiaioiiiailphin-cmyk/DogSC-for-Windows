"""Hard composition cases using local synthetic sources and no desktop capture."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import av
import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from engine import DEFAULT_STYLE, Renderer, build_audio, export_video
from engine.geometry import Layout
from engine.interaction import plan
from engine.loudness import Meter, integrated
from engine.sync import intervals, stamp
from test_engine_layers import write_image, checkerboard
from test_engine_video import document, make_video
from test_engine_audio import tone, pitch, wav


def timeline_entry(role, **kw):
    return dict(type=role, start=0., duration=2.) | kw


def quicktime(path):
    """Transparent qtrle, matching the offline HTML renderer's output."""
    with av.open(str(path), "w") as out:
        stream = out.add_stream("qtrle", rate=2)
        stream.width, stream.height, stream.pix_fmt = 320, 180, "argb"
        for index, alpha in enumerate((0, 128, 255, 255)):
            p = np.zeros((180, 320, 4), np.uint8)
            p[:, :160] = (25, 35, 215, alpha)
            frame = av.VideoFrame.from_ndarray(p, format="bgra")
            frame.pts = index
            out.mux(stream.encode(frame))
        out.mux(stream.encode())
    return str(path)


class BoundaryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="dogsc-boundary-")
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)

    def solid(self, name, bgr):
        return write_image(self.folder / name, np.full((180, 320, 3), bgr, np.uint8))

    def test_orientation_and_mirror_all_eight_display_matrices(self):
        q = np.zeros((80, 128, 3), np.uint8)
        q[:40, :64] = [220, 60, 20]
        q[40:, :64] = [40, 130, 220]
        q[:40, 64:] = [20, 200, 30]
        q[40:, 64:] = [110, 20, 210]
        cases = [(angle, False, False) for angle in (0, 90, -90, 180)]
        cases += [(angle, horizontal, not horizontal) for angle in (0, 90) for horizontal in (True, False)]
        for i, (angle, hf, vf) in enumerate(cases):
            with self.subTest(degrees=angle, hflip=hf, vflip=vf):
                path = self.folder / f"{i}.mov"
                with av.open(str(path), "w") as movie:
                    stream = movie.add_stream("libx264", rate=1)
                    stream.width, stream.height, stream.pix_fmt = 128, 80, "yuv420p"
                    stream.set_display_rotation(angle, hflip=hf, vflip=vf)
                    movie.mux(stream.encode(av.VideoFrame.from_ndarray(q, format="bgr24")))
                    movie.mux(stream.encode())
                expect = np.rot90(q, angle//90)
                if hf:
                    expect = np.fliplr(expect)
                if vf:
                    expect = np.flipud(expect)
                with Renderer(document(str(path))) as renderer:
                    frame = renderer.render(0., expect.shape[1], expect.shape[0])
                self.assertLess(np.abs(frame.astype(int) - expect).mean(), 6)

    def test_primary_or_blank_and_100x_audio(self):
        with Renderer({"duration": 1., "clips": []}) as r:
            self.assertEqual(r.render(0., 320, 180).max(), 0)
        audio = tone(self.folder / "speaker.wav", 415, seconds=16.)
        movie = make_video(self.folder / "screen.mp4", w=128, h=80, count=160, fps=10, linear=False)
        clip = dict(start=0., duration=.16, path=movie, system_audio=audio, speed=100.)
        project = dict(duration=.5, clips=[clip, clip | {"start": .16, "speed": 0., "in": .2},
            {"start": .32, "duration": .18, "path": ""}], style={"padding": 0, "shadow": 0})
        with Renderer(project) as renderer:
            a = renderer.render(.023, 128, 80)
            b = renderer.render(.052, 128, 80)
            self.assertGreater(b.mean() - a.mean(), 90.)
            np.testing.assert_array_equal(renderer.render(.16, 128, 80), renderer.render(.31, 128, 80))
            self.assertEqual(renderer.render(.32, 128, 80).max(), 0)
        path = self.folder / "out.wav"
        build_audio(project, path)
        result = wav(path)
        self.assertEqual(len(result), 24000)
        self.assertAlmostEqual(pitch(result[:7680]), 415, delta=5)
        self.assertFalse(np.any(result[7680:]))

    def test_clock_relative_anchor_preserves_legacy_absolute_and_cache_identity(self):
        from engine.clocks import TrackRange
        from engine.cache_store import playback_sync
        from formats.project import _sync
        clock = TrackRange(0., 9., 0., 5.)
        ref = dict(sourceEndTime=10., syncAnchors=[dict(sourceTime=7., offset=.1)])
        clip = {"in":0., "start":0., "duration":10., "speed":1., "sync":{"camera":_sync(ref)}}
        self.assertAlmostEqual(stamp(clip, "camera", 7., clock), 7.1)
        ref["syncAnchorsRelativeToClock"] = True
        clip["sync"]["camera"] = _sync(ref)
        self.assertAlmostEqual(stamp(clip, "camera", 7., clock), 6.7)
        clip["sync"]["camera"]["syncAnchors"][0]["offset"] = 0.
        self.assertAlmostEqual(stamp(clip, "camera", 7., clock), 6.6)
        self.assertEqual(playback_sync(clip)["camera"], _sync(dict(sourceEndTime=10.)))
        self.assertTrue(clip["sync"]["camera"]["syncAnchors"])

    def test_camera_and_audio_clock_slope_boundary(self):
        song = tone(self.folder / "clock.wav", 560, seconds=2.)
        clip = dict(start=.1, duration=1.2, path="", microphone=song, speed=1.,
                    sync={"microphone": {"startOffset": .2, "sourceStartTime": .3,
                           "sourceTimeScale": 1.25, "sourceEndTime": 1.4,
                           "syncAnchors": [{"sourceTime": .4, "offset": .1}, {"sourceTime": .8, "offset": 0.}]}})
        self.assertLess(stamp(clip, "microphone", .1), 0)
        self.assertAlmostEqual(stamp(clip, "microphone", .4), .65)
        self.assertAlmostEqual(stamp(clip, "microphone", .6), .85)
        self.assertLess(stamp(clip, "microphone", 1.18), 0)
        windows = list(intervals(clip, "microphone"))
        np.testing.assert_allclose(windows, [[.3, .5, .35, 1.5], [.5, .9, .65, 1.], [.9, 1.18, 1.05, 1.25]])
        target = self.folder / "anchors.wav"
        build_audio(dict(duration=1.3, clips=[clip]), target)
        signal = wav(target)
        self.assertFalse(signal[:14400].any())
        self.assertGreater(signal[19000:49900].std(), .16)
        self.assertFalse(signal[56640:].any())

    def test_motion_argb_in_front_and_camera_order(self):
        motion = quicktime(self.folder / "q.mov")
        p = document(self.solid("base.png", (200, 40, 40)))
        p["effects"] = [timeline_entry("motion", path=motion)]
        with Renderer(p) as renderer:
            empty = renderer.render(.1, 320, 180)
            blended = renderer.render(.55, 320, 180)
            solid = renderer.render(1.2, 320, 180)
            np.testing.assert_allclose(blended[40, 50], (112, 37, 128), atol=2)
            np.testing.assert_allclose(solid[40, 50], (25, 35, 215), atol=1)
            np.testing.assert_array_equal(solid[:, 166:], empty[:, 166:])
            p["clips"][0]["camera"] = self.solid("camera.png", (0, 255, 0))
            p["style"].update(camera_w=.35, camera_h=.5, camera_x=.25, camera_y=.5, camera_border=0.)
            self.assertGreater(renderer.render(1.2, 320, 180)[90, 80, 1], 250)
            p["effects"][0]["camera_mode"] = "behind"
            self.assertGreater(renderer.render(1.2, 320, 180)[90, 80, 2], 210)
            p["effects"][0].update(camera_mode="hidden", hide_screen=True)
            self.assertLess(renderer.render(1.2, 320, 180)[90, 260, 0], 150)

    def test_sticker_border_shadow_slides_layers_and_true_circle(self):
        p = document(self.solid("base.png", (170, 170, 170)))
        first = timeline_entry("image", layer=1, path=self.solid("first.png", (220, 15, 15)),
                               w=.6, h=.7, shape="circle", animation="slideLeft", enter_duration=.35,
                               exit_animation="slideRight", exit_duration=.25, border=10.,
                               border_color="#FFFFFF", shadow=.7, shadow_y=20, shadow_radius=12.)
        second = timeline_entry("image", layer=0, path=self.solid("second.png", (15, 15, 220)),
                                w=.9, h=.9, fit="stretch")
        p["effects"] = [first, second]
        with Renderer(p) as r:
            early, body, late = [r.render(t, 640, 360) for t in (.01, .8, 1.995)]
            self.assertGreater(early[180, 320, 2], 210)
            self.assertGreater(late[180, 320, 2], 210)
            self.assertGreater(body[180, 320, 0], 210)
            self.assertGreater(body[180, 450, 2], 200)
            self.assertGreater(body[180, 445, 1], 100)
            self.assertLess(body[312, 320, 2], body[40, 320, 2])
            first.update(layer=-1)
            self.assertGreater(r.render(.8, 640, 360)[180, 320, 2], 210)

    def test_source_mask_tracks_cropped_rotated_and_tilted_frame(self):
        media = write_image(self.folder / "tile.png", checkerboard())
        p = document(media)
        p["clips"][0]["crop"] = [.1, .15, .75, .65]
        p["style"].update(rotation=90, mirror=True, padding=6, shadow=0, background="none")
        p["effects"] = [timeline_entry("tilt", yaw=22, pitch=-12, roll=8, transition=.25),
                        timeline_entry("zoom", x=.49, y=.44, scale=1.45, transition=.25)]
        fx = timeline_entry("blur", space="source", x=.49, y=.44, w=.23, h=.28, radius=38, shape="rectangle")
        s = DEFAULT_STYLE | p["style"]
        layout = Layout.create(640, 360, p["clips"][0], s, 640, 360)
        pose = layout.pose(p["effects"], s, .6)
        center = pose.project(*layout.source.map(.49, .44))
        x, y = round(center.x()), round(center.y())
        with Renderer(p) as renderer:
            original = renderer.render(.6, 640, 360)
            p["effects"].append(fx)
            blurred = renderer.render(.6, 640, 360)
            self.assertGreater(original[y-15:y+15, x-15:x+15].std(), 90.)
            self.assertLess(blurred[y-15:y+15, x-15:x+15].std(), 30.)
            np.testing.assert_array_equal(blurred[:20, :20], original[:20, :20])

    def test_quiet_system_boost_follows_audible_microphone(self):
        from engine.audio import _calibrate, _plan
        from engine.loudness import SourceProcessor
        system = tone(self.folder/"quiet.wav", 1000, amplitude=.007)
        voice = tone(self.folder/"voice.wav", 1000, amplitude=.1)
        muted = tone(self.folder/"silence.wav", 1000, amplitude=0.)
        p = document("", system)
        p["style"].update(match_loudness=True, system_volume=1., mic_volume=1.)
        for mic, expected in ((voice, 1.), (muted, 10**(24/20)), (None, 10**(24/20))):
            p["clips"][0]["microphone"] = mic
            calibrated = _calibrate(_plan(p, 0., 2.), None)
            s = next(s for s in calibrated if s.role == "system")
            self.assertAlmostEqual(s.calibration, 10**(24/20))
            self.assertAlmostEqual(s.volume*s.calibration, expected)
        block = np.ones((2, 4800), np.float32)
        processor = SourceProcessor(10**(24/20))
        limited = processor.process(block)
        self.assertLessEqual(float(limited.max()), .841401)
        np.testing.assert_array_equal(limited[0], limited[1])

    def test_programme_meter_has_reference_gates_and_peak_limit(self):
        for amplitude, expected in ((1., 0.), (.1, -20.), (.01, -40.), (.0001, None)):
            samples = np.sin(2*np.pi * np.arange(96000) / 48) * amplitude
            data = np.repeat(samples[None, :], 2, axis=0)
            meter = Meter()
            for i in range(0, len(samples), 3991):
                meter.feed(data[:, i:i+3991])
            gain = meter.finish()
            self.assertEqual(len(meter.hops), 20)
            if expected is None:
                self.assertEqual(gain, 1.)
                self.assertIsNone(integrated(meter.hops))
            else:
                self.assertAlmostEqual(integrated(meter.hops), expected, delta=.03)
                self.assertAlmostEqual(gain, 10**(min(-16-expected, 14) / 20), delta=.01)
        self.assertIsNone(integrated([1.] * 10))
        self.assertIsNone(integrated([0.] * 50))
        source = tone(self.folder / "quiet.wav", 1000, amplitude=.1)
        p = document("", source)
        p["style"].update(match_loudness=True, system_volume=1.)
        path = self.folder / "normalized.wav"
        build_audio(p, path)
        self.assertAlmostEqual(np.max(np.abs(wav(path))), .1584, delta=.002)

    def test_sparse_effects_follow_trim_click_spacing_and_audio_only_export(self):
        events = [dict(time=t, location={"x": .3, "y": .4}, kind="leftClick")
                  for t in (.01, .42, .5, .77)]
        events.append(dict(time=1.22, kind="move", keyboardActivity="typing"))
        pointer = self.folder / "gestures.jsonl"
        pointer.write_text("\n".join(json.dumps(e) for e in reversed(events)), encoding="utf8")
        p = document("")
        p["clips"][0].update(pointer=str(pointer), speed=2., offsets={"pointer": .02})
        p["clips"][0]["in"] = .1
        p["style"].update(click_sounds=True, typing_sounds=True, cursor="none")
        cues = plan(p, 0., 2.)
        self.assertEqual(len(cues), 3)
        self.assertAlmostEqual(cues[1].level / cues[0].level, .30/.52)
        self.assertAlmostEqual((cues[0].start + np.argmax(np.abs(cues[0].samples[0]))) / 48000, .15, delta=.04)
        path = self.folder / "effects.wav"
        build_audio(p, path)
        signal = wav(path)
        self.assertGreater(np.abs(signal).max(), .03)
        self.assertFalse(np.any(signal[48000:]))
        segment = self.folder / "clip.wav"
        build_audio(p, segment, .22, .86)
        np.testing.assert_array_equal(wav(segment), signal[10560:41280])
        p["style"].update(motion_sounds=True, motion_sound="original")
        p["effects"] = [timeline_entry("zoom", transition=.5, scale=2.)]
        self.assertEqual(len(plan(p, 0., 2.)), 5)
        target = self.folder / "effects.m4a"
        export_video(p, target, width=320, height=180, fps=30, codec="aac", quality="high")
        with av.open(str(target)) as result:
            self.assertTrue(result.streams.audio)
            self.assertAlmostEqual(float(result.duration / av.time_base), 2., delta=.03)

    def test_audio_loop_and_ducking_ramps(self):
        song = tone(self.folder / "bed.wav", 400, seconds=.25, amplitude=.25)
        p = dict(duration=2., clips=[], effects=[timeline_entry("audio", path=song, loop=True, duck=True),
                 timeline_entry("subtitle", start=.75, duration=.5, text="讲话")])
        target = self.folder / "bed-mix.wav"
        build_audio(p, target)
        signal = wav(target)
        self.assertAlmostEqual(signal[3000:8000].max(), .25, delta=.002)
        self.assertAlmostEqual(signal[45500:49000].max(), .075, delta=.002)
        self.assertAlmostEqual(signal[-5000:].max(), .25, delta=.002)
        self.assertGreater(signal[30000:30450].max(), .14)
        self.assertLess(signal[30000:30450].max(), .18)


if __name__ == "__main__":
    unittest.main()
