"""v0.4.3 EditorEffectTransfer, local synthetic edits and assets only."""
from copy import deepcopy
import json
import os
from pathlib import Path
import tempfile
import unittest
import wave

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("DOGSC_TEST_OFFLINE", "1")

from studio import storage
from studio.clip_placement import attribute_source
from studio.document import Document, new_clip, new_project, track, uid
from studio.timeline_transfer import Projection, remove_selection
from test_storage import make_video


def session(path="base.mp4"):
    cuts = [new_clip(path, 1., source_duration=6., **{"in": float(i)}) for i in range(6)]
    return Document(new_project("Test", cuts, 640, 360, 30))


def mixed_selection(doc, movie="movie.mp4", sound="sound.wav"):
    audio = doc.add_effect("audio", .125, .5, path=str(sound), lane=0, **{"in": .125})
    video = doc.add_effect("video", .125, .75, path=str(movie), layer=2, **{"in": .125})
    title = doc.add_effect("text", .125, .75, layer=1, text="Fixture")
    cue = doc.add_effect("subtitle", .25, .5, text="Fixture", second="校准")
    group = uid()
    video.update(audio_group=group, audio_parts=[])
    audio.update(video_origin=dict(group=group, microphone=True))
    cuts = doc.data["clips"]
    doc.choose(cuts[0], cuts[2], audio, video, title, cue)
    return group


class PlacementTests(unittest.TestCase):
    def test_nonadjacent_primary_only_packs_and_uses_end_of_last_original(self):
        d = session()
        mixed_selection(d)
        d.choose(d.data["clips"][2], d.data["clips"][0])
        old = d._snapshot()
        payload = d.copy_selection()
        self.assertEqual(payload["items"], [])
        self.assertEqual(len(payload["copied"]["items"]), 1)
        self.assertEqual(payload["end"], 3.)
        d.paste(payload, duplicate=True)
        self.assertEqual([(c["start"], c["in"]) for c in d.selected()], [(3., 0.), (4., 2.)])
        self.assertEqual(len(d.data["effects"]), 4)
        self.assertEqual(d.position, 3.)
        self.assertEqual(d.duration, 8.)
        d.undo()
        self.assertEqual(d._snapshot(), old)

    def test_mixed_runs_gaps_and_detached_groups(self):
        d = session()
        group = mixed_selection(d)
        d.data["hidden"] = ["sticker", "music", "text", "subtitle", "tilt"]
        old, count = d._snapshot(), len(d.undo_stack)
        payload = d.copy_selection()
        self.assertIsNone(attribute_source(payload))
        self.assertEqual(len(payload["copied"]["items"]), 6)
        d.paste(payload, duplicate=True)
        new = d.selected()
        self.assertEqual([(track(e), e["start"]) for e in new],
                         [("screen", 3.), ("screen", 5.), ("music", 3.125), ("subtitle", 3.25),
                          ("text", 3.125), ("sticker", 3.125)])
        self.assertEqual(d.data["hidden"], ["tilt"])
        self.assertEqual(new[2]["video_origin"]["group"], new[-1]["audio_group"])
        self.assertNotEqual(new[-1]["audio_group"], group)
        self.assertEqual(len(d.undo_stack), count + 1)
        self.assertTrue(all(e["id"] not in old[1] for e in new))
        d.undo()
        self.assertEqual(d._snapshot(), old)
        d.undo(True)
        self.assertEqual([e["id"] for e in d.selected()], [e["id"] for e in new])

    def test_subtitle_snap_conflict_final_frame_and_locks(self):
        d = session()
        cue = d.add_effect("subtitle", 1., 1., text="A", second="B")
        payload = d.copy_selection()
        for at, tolerance, expected in ((2.07, .1, 2.), (2.073, 0., 2 + 2/30), (5.01, 0., 5.)):
            with self.subTest(at=at):
                self.assertAlmostEqual(d.paste(payload, at, tolerance=tolerance), expected)
                self.assertAlmostEqual(d.selected()[0]["start"], expected)
                self.assertEqual(d.selected()[0]["second"], "B")
                d.undo()
        for at, lock, message in ((1.5, [], "同轨道|track"), (5.1, [], "片尾|end"), (3., ["subtitle"], "锁定|locked")):
            with self.subTest(at=at):
                d.data["locks"] = lock
                old = d._snapshot()
                count = len(d.undo_stack)
                with self.assertRaisesRegex(ValueError, message):
                    d.paste(payload, at)
                self.assertEqual(d._snapshot(), old)
                self.assertEqual(len(d.undo_stack), count)
                self.assertEqual(d.selection, [cue["id"]])

    def test_cut_mixed_then_restore_and_reject_cross_project_primary(self):
        d = session()
        mixed_selection(d)
        clipboard = d.copy_selection()
        old = d._snapshot()
        remove_selection(d, keep_last=False)
        self.assertEqual(d.duration, 4.)
        self.assertEqual(d.data["effects"], [])
        d.paste(clipboard, 0.)
        self.assertEqual([c["in"] for c in d.data["clips"]], list(range(6)))
        self.assertEqual(len(d.selected()), 6)
        d.undo()
        d.undo()
        self.assertEqual(d._snapshot(), old)
        other = session()
        with self.assertRaisesRegex(ValueError, "原项目|project"):
            other.paste(clipboard, 0.)
        self.assertFalse(other.dirty)

    def test_copy_freezes_appearance_without_baking_inherited_style(self):
        d = session()
        d.data["style"]["radius"] = 13.
        d.choose(d.data["clips"][0])
        payload = d.copy_selection()
        d.data["style"]["radius"] = 23.
        self.assertEqual(attribute_source(payload)["style"]["radius"], 13.)
        d.paste(payload, 4.)
        self.assertEqual(d.selected()[0]["style"], {})

    def test_legacy_source_marker_survives_cut_with_no_occurrences_then_paste(self):
        d = session()
        mark = d.add_effect("marker", .5, 0., text="A")
        d.choose(d.data["clips"][0])
        before = d._snapshot()
        payload = d.copy_selection()
        remove_selection(d, keep_last=False)
        self.assertFalse(d.data["markers"])
        d.paste(payload, .0)
        self.assertEqual([m["start"] for m in d.data["markers"]], [.5])
        d.undo()
        d.undo()
        self.assertEqual(d._snapshot(), before)
        d.paste(payload, 3.)
        self.assertEqual([m["start"] for m in d.data["markers"]], [.5, 3.5])
        self.assertEqual({m["source_marker_id"] for m in d.data["markers"]}, {mark["id"]})
        self.assertEqual(len({m["id"] for m in d.data["markers"]}), 2)

    def test_motion_pairs_singleton_unlinks_and_missing_camera_is_atomic(self):
        d = session()
        d.data["clips"][0]["camera"] = "synthetic-camera.mp4"
        pair, movement = uid(), uid()
        zoom = d.add_effect("zoom", .25, .75, transition=.1, exit_transition=.2, group_id=movement)
        tilt = d.add_effect("tilt", .25, .75, transition=.1, exit_transition=.2, group_id=pair)
        cam = dict(id=uid(), type="camera_motion", start=.25, duration=.75,
                   transition=.10, exit_transition=.15, group_id=pair)
        d.data["camera_motion"] = [cam]
        d.choose(zoom, tilt)
        old = d._snapshot()
        d.paste(d.copy_selection(), 3.)
        a, b = d.selected()
        self.assertNotEqual(a["group_id"], movement)
        self.assertNotIn("group_id", b)
        for row in old[0]["effects"] + old[0]["camera_motion"]:
            self.assertEqual(d.lookup(row["id"]), row)
        d.undo()
        d.choose(zoom, tilt, cam)
        payload = d.copy_selection()
        d.paste(payload, 3.)
        a, b, c = d.selected()
        self.assertNotEqual(b["group_id"], pair)
        self.assertEqual(b["group_id"], c["group_id"])
        self.assertEqual(c["start"], 3.)
        d.undo()
        d.data["clips"][0].pop("camera")
        previous = d._snapshot()
        with self.assertRaisesRegex(ValueError, "摄像头|camera"):
            d.paste(payload, 3.)
        self.assertEqual(d._snapshot(), previous)

    def test_clipboard_and_transfer_accept_timezone_normalized_asset_dates(self):
        d = session()
        d.data.update(assets=["second.mp4"], asset_info={"second.mp4": dict(
            id=uid(), name="second", kind="video", importedAt="2026-03-01T03:04:05.678+08:00")})
        packet = Projection(d.data)
        self.assertEqual(packet.timeline["mediaAssets"][0]["importedAt"], "2026-02-28T19:04:05Z")
        self.assertEqual(packet.run("baseline")["mediaAssets"][0]["importedAt"], "2026-02-28T19:04:05Z")
        d.choose(d.data["clips"][0])
        d.paste(d.copy_selection(), 6.)
        self.assertEqual(d.data["asset_info"]["second.mp4"]["importedAt"], "2026-03-01T03:04:05.678+08:00")

    def test_saved_mixed_project_preserves_both_formats(self):
        with tempfile.TemporaryDirectory(prefix="dogsc-place-") as td:
            root = Path(td)
            base, movie, sound = root/"base.mp4", root/"overlay.mp4", root/"tone.wav"
            make_video(base, 640, 360, 6, 30)
            make_video(movie, 320, 180, 1, 30)
            with wave.open(str(sound), "wb") as out:
                out.setparams((1, 2, 48000, 48000, "NONE", ""))
                out.writeframes(bytes(96000))
            d = session(base)
            mixed_selection(d, movie, sound)
            clipboard = d.copy_selection()
            self.assertNotIn(str(root).replace("\\", "/"), json.dumps(clipboard["copied"]).replace("\\\\", "/"))
            d.paste(clipboard, duplicate=True)
            path = root/"duplicate.dogscproject"
            storage.save(d.data, path, create=True)
            raw = json.loads((path/"project.json").read_text("utf8"))
            self.assertEqual(raw["version"], 28)
            for key in ("dogscWindows", "edit", "upstream"):
                raw.pop(key, None)
            mac, notes = storage.import_mac(raw, path)
            self.assertFalse(notes)
            for data in (storage.load(path)[0], mac):
                with self.subTest(native=data is mac):
                    self.assertEqual([c["in"] for c in data["clips"]], [0., 1., 2., 0., 3., 2., 4., 5.])
                    self.assertEqual(data["duration"], 8.)
                    videos, sounds, captions = ([e for e in data["effects"] if e["type"] == k]
                                                for k in ("video", "audio", "subtitle"))
                    self.assertEqual([(c["start"], c["duration"]) for c in captions], [(.25, .5), (3.25, .5)])
                    self.assertEqual([(c["start"], c["in"]) for c in videos], [(.125, .125), (3.125, .125)])
                    self.assertEqual([c["audio_group"] for c in videos], [c["video_origin"]["group"] for c in sounds])
                    self.assertNotEqual(videos[0]["audio_group"], videos[1]["audio_group"])


if __name__ == "__main__":
    unittest.main()

