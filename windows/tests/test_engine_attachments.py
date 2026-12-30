"""Detached audio retains source alignment through trims and speed changes."""
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from engine import build_audio, split_audio, join_audio
from test_engine_audio import tone, wav, pitch
from test_engine_video import document, make_video


class AttachmentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="dogsc-attachments-")
        self.addCleanup(self.tmp.cleanup)
        self.root = root = Path(self.tmp.name)
        self.video = make_video(root / "picture.mp4")
        self.system = tone(root / "system.wav", 353., 4., amplitude=.21)
        self.mic = tone(root / "mic.wav", 701., 4., amplitude=.18)
        self.doc = document(self.video, self.system)
        self.clip = self.doc["clips"][0]
        self.clip.update(microphone=self.mic, offsets={"microphone": -.4}, volume=.8)
        self.clip["in"] = .2

    def mixed(self, name):
        path = self.root / (name + ".wav")
        build_audio(self.doc, path)
        return wav(path)

    def test_round_trip_tracks_and_clocks(self):
        baseline = self.mixed("native")
        tracks = split_audio(self.doc, self.clip)
        self.assertEqual(len(tracks), 2)
        self.assertTrue(tracks[1]["video_origin"]["microphone"])
        self.assertEqual(tracks[0]["video_origin"]["group"], tracks[1]["video_origin"]["group"])
        self.assertAlmostEqual(tracks[1]["start"], .2)
        self.assertAlmostEqual(tracks[1]["duration"], 1.8)
        self.clip.update(audio_parts=[], audio_group=tracks[0]["video_origin"]["group"])
        self.assertFalse(np.any(self.mixed("detached")))
        self.doc["effects"] = tracks
        np.testing.assert_allclose(self.mixed("standalone"), baseline, atol=1/32767)
        tracks[0]["start"] = .23
        parts = join_audio(self.clip, tracks)
        self.assertEqual(len(parts), 2)
        self.assertAlmostEqual(parts[0]["start"], .2)
        self.assertAlmostEqual(parts[1]["start"], .4)
        self.clip.pop("audio_group")
        self.clip.update(audio_parts=parts, volume=1., style=dict(system_volume=1., mic_volume=1.))
        self.doc["effects"] = []
        np.testing.assert_allclose(self.mixed("linked"), baseline, atol=1/32767)
        self.clip.update(speed=2.)
        self.clip["in"] = 1.2
        shortened = self.mixed("trim")
        self.assertGreater(np.max(np.abs(shortened[:18000])), .1)
        self.assertFalse(np.any(shortened[24200:]))

    def test_auxiliary_clock_anchor_and_frozen_video(self):
        clip = self.clip
        clip.update(sync={"system_audio": dict(sourceTimeScale=1., syncAnchors=[
            dict(sourceTime=.5, offset=.1), dict(sourceTime=1., offset=.1)])}, microphone="", speed=1.25)
        tracks = split_audio(self.doc, clip)
        self.assertEqual(len(tracks), 3)
        self.assertAlmostEqual(tracks[0]["speed"], 1.5)
        self.assertAlmostEqual(tracks[1]["speed"], 1.25)
        self.assertAlmostEqual(tracks[1]["in"], .6)
        self.assertAlmostEqual(sum(e["duration"] for e in tracks), 2.)
        clip.update(speed=0.)
        self.assertEqual(split_audio(self.doc, clip), [])

    def test_motion_soundtrack_loudness_and_detach(self):
        self.clip.update(system_audio="", microphone="")
        fx = dict(type="motion", path=self.video, start=.25, duration=.8, speed=1.25, volume=.6,
                  soundtrack={"path": self.mic, "fade_in": .1, "fade_out": .18, "volume": .8})
        self.doc["effects"] = [fx]
        native = self.mixed("native")
        self.assertAlmostEqual(pitch(native[16000:44500]), 701., delta=3.)
        self.assertFalse(np.any(native[:11800]))
        self.assertFalse(np.any(native[51000:]))
        track, = split_audio(self.doc, fx)
        self.assertAlmostEqual(track["volume"], .48)
        self.assertAlmostEqual(track["fade_in"], .1)
        self.assertAlmostEqual(track["speed"], 1.25)
        fx["audio_parts"] = []
        self.doc["effects"].append(track)
        np.testing.assert_allclose(self.mixed("standalone"), native, atol=1/32767)


if __name__ == "__main__":
    unittest.main()
