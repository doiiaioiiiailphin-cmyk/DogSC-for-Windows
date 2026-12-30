import unittest
import random
import copy
from studio.document import Document, new_project, new_clip, uid, finish, clip_at
from studio.subtitles import parse_srt, format_srt


def example():
    return Document(new_project("试录", [new_clip("screen.mp4", 10)], 1920, 1080))


class EditTests(unittest.TestCase):
    def test_cut_ranges_preserves_locked_speech_alignment(self):
        d=example()
        d.add_effect("subtitle",2.,1.75,text="Synthetic")
        d.data["locks"]=["subtitle"]
        original=d._snapshot()
        self.assertEqual(d.cut_ranges([(.5,1.5)]),[])
        self.assertEqual(d.cut_ranges([(2.5,4.)]),[])
        self.assertEqual(d._snapshot(),original)
        # Cutting after the cue leaves it untouched and is therefore allowed.
        self.assertEqual(d.cut_ranges([(5.,6.)]),[(5.,6.)])
        self.assertEqual(d.data["effects"],original[0]["effects"])

    def test_cut_ranges_returns_actual_original_clock_union(self):
        d=Document(new_project("Cut", [new_clip("movie.mp4",s) for s in (2.,2.,3.,3.)],320,180))
        before=d._snapshot()
        d.position=8.5
        # _cut preserves an existing boundary within 1/120s. Requests are
        # deliberately unordered, overlapping, and touching across two cuts.
        spans=d.cut_ranges(iter([(7.004,8.),(2.005,3.),(2.5,3.5),(3.5,3.998)]))
        self.assertEqual(spans,[(2.,4.),(7.,8.)])
        self.assertAlmostEqual(d.duration,7.)
        self.assertAlmostEqual(d.position,5.5)
        d.undo()
        self.assertEqual(d.data,before[0])
        self.assertEqual(d.cut_ranges([(-3.,1.),(9.,12.)]),[(0.,1.),(9.,10.)])
        self.assertAlmostEqual(d.duration,8.)
        d.undo()
        revision=d.revision
        for ranges in ([],None,[(2.,2.)]):
            self.assertEqual(d.cut_ranges(ranges),[])
        d.data["locks"]=["screen"]
        self.assertEqual(d.cut_ranges([(1.,2.)]),[])
        self.assertEqual(d.revision,revision)
        self.assertAlmostEqual(d.duration,10.)

    def test_camera_and_screen_effects_follow_clips(self):
        source = example().data
        source.update(
            camera_motion=[
                dict(id=uid(), start=1.0, duration=6.0, transition=0.4, exit_transition=0.2, shape="circle")
            ],
            screen_effects=[dict(id=uid(), start=1.0, duration=5.0, vignette=0.5)],
        )
        d = Document(source)
        old = copy.deepcopy(d.data)
        d.set_speed(d.data["clips"][0], 2.0)
        self.assertAlmostEqual(d.data["camera_motion"][0]["transition"], 0.2)
        self.assertAlmostEqual(d.data["screen_effects"][0]["duration"], 2.5)
        d.cut_ranges([(1.0, 2.0)])
        self.assertAlmostEqual(sum(e["duration"] for e in d.data["screen_effects"]), 1.5)
        self.assertEqual(len(d.data["camera_motion"]), 2)
        d.choose(*d.data["clips"])
        d.paste(d.copy_selection(), d.duration)
        # EditorEffectTransfer.swift snapshot(from:selections:context:) copies
        # only the selection. The old adapter doubled 2 unselected motions to 4.
        self.assertEqual(len(d.data["camera_motion"]), 2)
        self.assertAlmostEqual(sum(e["duration"] for e in d.data["screen_effects"]), 1.5)
        self.assertAlmostEqual(d.duration, 8.)
        self.assertEqual(len({i["id"] for i in d.items(auxiliary=True)}), len(list(d.items(auxiliary=True))))
        d.undo()
        d.undo()
        d.undo()
        self.assertEqual(d.data, old)

    def test_duplicate_end_effect(self):
        d = example()
        d.add_effect("text", 8.0, 2.0, text="片尾")
        # EditorEffectTransfer.swift place(_:into:context:at:outputDuration:mode:)
        # rejects a 2 s title at 10 s. The old clamp pasted it at 8 s instead.
        payload = d.copy_selection()
        before = d._snapshot()
        undo = len(d.undo_stack)
        for duplicate in (False, True):
            with self.assertRaisesRegex(ValueError, "片尾|end"):
                d.paste(payload, d.duration, duplicate=duplicate)
        self.assertEqual(d._snapshot(), before)
        self.assertEqual(len(d.undo_stack), undo)
        # An explicit in-range paste still produces two complete titles.
        d.paste(payload, 6.0)
        self.assertEqual(len(d.data["effects"]), 2)
        self.assertEqual(d.selected()[0]["duration"], 2.0)
        d.undo()
        self.assertEqual(len(d.data["effects"]), 1)

    def test_ripple_and_restore(self):
        d = example()
        d.add_effect("subtitle", 3, 5, text="你好！")
        d.add_effect("marker", 7, 0)
        d.choose()
        prev = copy.deepcopy(d.data)
        d.split(4)
        d.split(6)
        d.choose(d.data["clips"][1])
        d.delete()
        self.assertEqual(d.duration, 8)
        self.assertEqual(d.data["clips"][-1]["in"], 6)
        self.assertEqual([e["duration"] for e in d.data["effects"]], [1, 2])
        self.assertEqual(d.data["markers"][0]["start"], 5)
        for i in range(3):
            d.undo()
        self.assertEqual(d.data, prev)
        for i in range(3):
            d.undo(True)
        self.assertEqual(d.duration, 8)

    def test_speed_freeze_and_trim(self):
        d = example()
        d.add_effect("marker", 5, 0)
        d.set_speed(d.data["clips"][0], 2.0)
        self.assertEqual(d.duration, 5)
        self.assertEqual(d.data["markers"][0]["start"], 2.5)
        d.freeze(2)
        self.assertEqual(d.duration, 7)
        self.assertEqual(d.data["clips"][1]["in"], 4.0)
        self.assertEqual(d.data["clips"][2]["in"], 4.0)
        self.assertEqual(d.data["markers"][0]["start"], 4.5)
        d.trim(d.data["clips"][2], 4.3, True)
        self.assertAlmostEqual(d.data["clips"][2]["in"], 4.6)
        self.assertAlmostEqual(d.data["markers"][0]["start"], 4.2)
        d.trim(d.data["clips"][2], 3.7, True)
        self.assertAlmostEqual(d.duration, 7.0)

    def test_group_undo_and_no_loss(self):
        d = example()
        d.begin("拖拽")
        for i in range(20):
            d.rewind_gesture()
            d.trim(d.data["clips"][0], i * 0.1, True)
        d.commit()
        self.assertAlmostEqual(d.duration, 8.1)
        self.assertEqual(len(d.undo_stack), 1)
        d.undo()
        self.assertFalse(d.dirty)
        d.choose(*d.data["clips"])
        with self.assertRaises(ValueError):
            d.delete()
        self.assertFalse(d.dirty)

    def test_cut_and_attributes(self):
        d = example()
        d.add_effect("audio", 1, 8, path="music.wav")
        d.cut_ranges([(2.0, 4.0), (7.0, 8.0)])
        self.assertEqual(d.duration, 7.0)
        self.assertEqual([e["in"] for e in d.data["effects"]], [0.0, 3.0, 7.0])
        c = d.data["clips"][0]
        d.choose(c)
        d.paste_attributes(dict(c, volume=0.6, path="xx", speed=3), ["volume", "path", "speed"])
        self.assertEqual(c["volume"], 0.6)
        self.assertEqual(c["path"], "screen.mp4")
        self.assertEqual(c["speed"], 1.0)
        d.paste(d.copy_selection(), d.duration)
        self.assertEqual(d.duration, 9.0)

    def test_subtitles(self):
        data = "1\r\n00:00:01,235 --> 00:00:03,504\r\n你好\r\nHello\r\n\r\n2\r\n00:00:04,101 --> 00:00:07,990\r\n再见\r\n"
        cues = parse_srt(data)
        self.assertEqual(len(cues), 2)
        self.assertEqual(cues[0]["second"], "Hello")
        self.assertEqual(format_srt(cues), data.replace("\r", ""))

    def test_random_integrity(self):
        rng = random.Random(2584)
        d = example()
        for i in range(200):
            t = rng.random() * d.duration
            c = clip_at(d.data, t)
            d.choose(c)
            action = rng.randrange(8)
            if action == 0:
                d.split(t)
            elif action == 1:
                d.freeze(t)
            elif action == 2:
                d.reorder(c, rng.randrange(len(d.data["clips"])))
            elif action == 3 and len(d.data["clips"]) > 1:
                d.delete()
            elif action == 4 and c["duration"] > 1:
                d.set_speed(c, rng.choice([0.5, 1.0, 1.25, 2.0]))
            elif action == 5:
                d.add_effect("marker", t, 0)
            elif action == 6:
                d.undo()
            else:
                d.add_effect("zoom", t, 2.0)
            self.assertEqual(len({x["id"] for x in d.items()}), len(list(d.items())))
            self.assertTrue(all(0 <= e["start"] <= finish(e) <= d.duration + 0.000001 for e in d.items()))
            self.assertTrue(
                all(
                    c["in"] + c["speed"] * c["duration"] <= c["source_duration"] + 0.000001
                    for c in d.data["clips"]
                )
            )
            self.assertAlmostEqual(sum(c["duration"] for c in d.data["clips"]), d.duration)


if __name__ == "__main__":
    unittest.main()
