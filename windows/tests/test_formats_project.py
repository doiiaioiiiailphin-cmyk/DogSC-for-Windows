"""Synthetic native packages. Exercise the native tree without relying on edit."""
import copy
import json
import os
import sys
import tempfile
import unittest
import uuid
from datetime import datetime
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import av
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from engine import Renderer, build_audio
from formats import load_mac, build_mac
from formats.common import PRIMARY, FULL_SEGMENT, uuid_for
from studio.document import new_clip, new_project, uid
from test_engine_audio import tone, wav, pitch
from test_engine_layers import write_image, pointer_file
from test_engine_video import make_video


class PackageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="dogsc-mac-")
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.root = Path(cls.tmp.name)
        media = cls.root / "media"
        media.mkdir()
        (cls.root / "events").mkdir()
        make_video(media / "screen-0001.mp4")
        make_video(media / "人物.mp4", w=180, h=320)
        tone(media / "system.wav", 428)
        tone(media / "microphone.wav", 633)
        pointer_file(cls.root / "events/pointer.jsonl")
        write_image(media / "贴图.png", np.full((64, 128, 4), (155, 0, 127, 144), np.uint8))

    def primary(self):
        c = new_clip("media/screen-0001.mp4", 1.)
        c.update(camera="media/人物.mp4", pointer="events/pointer.jsonl", microphone="media/microphone.wav",
                 offsets={"camera": .12, "pointer": -.02, "microphone": .03})
        return c

    def graph(self):
        a, b, c = self.primary(), self.primary(), new_clip("media/人物.mp4", 1)
        a["in"] = .125
        a.update(crop=[.05, .15, .8, .78], volume=.5)
        b.update(speed=2., duration=.75, style={"shadow": .6, "camera_mirror": False, "cursor": "cross"})
        b["in"] = .2
        doc = new_project("样片", [a, b, c], 1920, 1080, 60, style={
            "background": "pattern", "pattern": "auroraFluid", "border": 3, "border_color": "#8833CC",
            "frame": "macDark", "camera_beauty": .34, "camera_whitening": .12,
            "camera_shape": "rounded", "camera_mirror": True, "camera_x": .72, "camera_y": .66,
            "opening": "headline", "opening_headline": "场景标题", "click": "burst"})
        doc["markers"] = [dict(id=uid(), start=2.12, duration=.06, text="镜头"), dict(id=uid(), start=.01, text="开始")]
        doc["assets"] = ["media/screen-0001.mp4", "media/人物.mp4", "media/贴图.png", "media/system.wav"]
        return doc

    def round_trip(self, doc):
        before = copy.deepcopy(doc)
        native = build_mac(doc, folder=self.root)
        self.assertEqual(doc, before)
        serialized = json.dumps(native, ensure_ascii=False, allow_nan=False)
        self.assertNotIn(str(self.root).replace("\\", "\\\\"), serialized)
        self.assertNotIn("dogscWindows", native)
        self.assertNotIn("edit", native)
        decoded = json.loads(serialized)
        from studio.diagnostics import verify_native_project
        self.assertEqual(verify_native_project(decoded), 3)
        result, warnings = load_mac(self.root / "project.json", decoded)
        self.assertEqual([], warnings)
        self.assertEqual(decoded, native)
        self.assertAlmostEqual(result["duration"], doc["duration"])
        return native, result

    def test_source_frame_grid_is_independent_of_export_rate(self):
        # RecorderCore/RecordingSource.captureFrameRate(for:) uses the visible source.
        from studio.document import frame_rate, frame_time
        from studio.recordings import raw_sources
        from studio.storage import map_files
        source = self.graph()
        for clip, rate in zip(source["clips"], (30, 30, 120)):
            clip["capture_fps"] = rate
        for _ in range(2):
            native, source = self.round_trip(source)
            self.assertEqual(native["capture"]["captureFrameRate"], 30)
            self.assertEqual(native["additionalSources"][0]["capture"]["captureFrameRate"], 120)
            self.assertEqual(native["exportSettings"]["frameRate"], 60)
            self.assertEqual([c["capture_fps"] for c in source["clips"]], [30, 30, 120])
            self.assertEqual([c["capture_fps"] for c in raw_sources(source)], [30, 120])
            self.assertEqual([frame_rate(source,t) for t in (.89,1.75)], [30,120])
            self.assertAlmostEqual(frame_time(source,.89), .90)
            self.assertAlmostEqual(frame_time(source,.89,1.75), 107/120)
            self.assertAlmostEqual(frame_time(source,source["duration"]-.001),source["duration"])
            source = map_files(source, lambda path: Path(path).relative_to(self.root.resolve()).as_posix())

    def test_custom_aspect_ratio_survives_preset_and_pixel_rounding(self):
        doc = self.graph()
        doc["custom_ratio"] = [4.125, 2.3203125]
        for mode in ("16:9", "自定义", "适应"):
            doc["ratio"] = mode
            encoded, restored = self.round_trip(doc)
            self.assertEqual(encoded["canvas"]["customAspectRatio"], {"width": 4.125, "height": 2.3203125})
            self.assertEqual(restored["custom_ratio"], doc["custom_ratio"])
            self.assertEqual(restored["ratio"], mode)

    def test_mosaic_transitions_keep_inactive_durations(self):
        doc = self.graph()
        doc["effects"] = [dict(id=uid(), type=kind, start=i * .3, duration=.25,
                               transition_style=style, space="source", fade_in=.04, fade_out=.09)
                          for i, (kind, style) in enumerate((k, s) for k in ("blur", "spotlight")
                                                             for s in ("none", "linear", "smooth"))]
        native, windows = self.round_trip(doc)
        expected = [fx["transition_style"] for fx in doc["effects"]]
        masks = native["timeline"]["mosaicClips"]
        self.assertEqual([fx["transitionStyle"] for fx in masks], expected)
        self.assertEqual([fx["transition_style"] for fx in windows["effects"]], expected)
        for fx in windows["effects"]:
            self.assertEqual((fx["fade_in"], fx["fade_out"]), (.04, .09))
        for mask in masks:
            for key in ("transitionStyle", "transitionInDuration", "transitionOutDuration"):
                del mask[key]
        old, warnings = load_mac(self.root / "project.json", native)
        self.assertEqual(warnings, [])
        for fx in old["effects"]:
            self.assertEqual(fx["transition_style"], "smooth" if fx["type"] == "spotlight" else "none")
            self.assertEqual((fx["fade_in"], fx["fade_out"]), (.3, .3))

    def test_unused_recording_tracks_markers_and_crops_survive(self):
        main = dict(id=PRIMARY, name="录制", path="media/screen-0001.mp4", crop=[.1, .1, .8, .8],
                    markers=[dict(id=uid(), type="marker", start=.3, duration=.1, text="可见"),
                             dict(id=uid(), type="marker", start=1.8, duration=0., text="未剪入")])
        other = dict(id=uid(), name="另一条", path="media/人物.mp4", system_audio="media/system.wav",
                     camera="media/screen-0001.mp4", microphone="media/microphone.wav", pointer="events/pointer.jsonl",
                     offsets={"camera": .2, "pointer": -.1}, sync={"microphone": {"sourceTimeScale": .998}},
                     crop=[.2, .3, .7, .5], camera_crop=[.3, .2, .7, .75], color_index=5,
                     markers=[dict(id=uid(), type="marker", start=.5, duration=.2, number=14, text="备用")])
        c = new_clip(main["path"], .5, source_id=PRIMARY)
        c["in"] = .1
        doc = new_project("源时钟", [c], 320, 180, recordings=[other, main])
        doc["markers"] = [dict(id=uid(), type="marker", start=.2, duration=.1, text="可见")]
        native, restored = self.round_trip(doc)
        self.assertEqual(len(native["additionalSources"]), 1)
        self.assertEqual(native["additionalSources"][0]["id"], other["id"])
        self.assertEqual(len(native["recordingMarkers"]), 3)
        self.assertEqual([m["text"] for m in restored["markers"]], ["可见"])
        self.assertEqual(restored["clips"][0]["crop"], [0., 0., 1., 1.])
        self.assertNotIn("pointer", restored["clips"][0])
        self.assertEqual(restored["recordings"][0]["crop"], main["crop"])
        unused = restored["recordings"][1]
        self.assertIn(unused["path"], restored["assets"])
        self.assertEqual(unused["source_duration"], 2.)
        for key in ("id", "name", "offsets", "crop", "camera_crop", "color_index", "markers"):
            self.assertEqual(unused[key], other[key])
        self.assertEqual(unused["sync"]["microphone"]["sourceTimeScale"], .998)
        for key in ("path", "system_audio", "microphone", "pointer", "camera"):
            self.assertEqual(Path(unused[key]), self.root / other[key])
        c = new_clip(other["path"], 1., source_id=other["id"], crop=other["crop"])
        doc = new_project("顺序变化", [c], 320, 180, recordings=[other, main])
        graph, restored = self.round_trip(doc)
        self.assertEqual(graph["timeline"]["sourceSequence"]["segments"][0]["sourceID"], other["id"])
        self.assertEqual(restored["markers"][0]["text"], "备用")

    def test_media_folders_sources_and_relative_path_deduplication(self):
        from studio.storage import load, map_files, save
        doc = self.graph()
        main, other, image, audio = doc["assets"]
        folder, generated, empty = uid(), uid(), uid()
        metadata = dict(id=uid(), importedAt="2024-03-25T17:08:00Z", name="透明标记.png", kind="image")
        doc["asset_info"] = {image: metadata}
        doc["assets"].extend([image, image.replace("/", "\\")])
        doc["asset_folders"] = [
            dict(id=folder, name="镜头原片", assets=[main, other, main]),
            dict(id=generated, name="我的配图", assets=[image, audio, image], generatedKind="image"),
            dict(id=empty, name="空", assets=[])]
        native, restored = self.round_trip(doc)
        timeline = native["timeline"]
        self.assertEqual([asset["path"] for asset in timeline["mediaAssets"]], [image, audio])
        self.assertEqual(timeline["mediaAssets"][0], dict(metadata, path=image))
        locations = timeline["mediaFolders"]["membership"]
        self.assertEqual(locations, [PRIMARY, folder, native["additionalSources"][0]["id"], folder,
                                     metadata["id"], generated, timeline["mediaAssets"][1]["id"], generated])
        self.assertEqual([f["name"] for f in restored["asset_folders"]], ["镜头原片", "我的配图", "空"])
        self.assertEqual([len(f["assets"]) for f in restored["asset_folders"]], [2, 2, 0])
        self.assertEqual(restored["asset_folders"][1]["generatedKind"], "image")
        self.assertEqual(restored["asset_info"][str((self.root / image).resolve())], metadata)
        self.assertEqual(len(restored["assets"]), 4)

        # Two spellings of one file map to exactly one copied relative path
        # and one metadata entry, even after reopening a real Windows package.
        alias = str(self.root / image).replace("\\", "/")
        restored["assets"].append(alias)
        restored["asset_folders"][1]["assets"].append(alias)
        destination = self.root / "另存.dogscproject"
        save(restored, destination, create=True)
        package = json.loads((destination / "project.json").read_text(encoding="utf8"))
        self.assertEqual(len(package["edit"]["assets"]), 4)
        self.assertEqual(len(package["edit"]["asset_info"]), 2)
        self.assertEqual(len(package["edit"]["asset_folders"][1]["assets"]), 2)
        self.assertEqual(package["edit"]["asset_info"][image], metadata)
        self.assertEqual(package["timeline"]["mediaFolders"], timeline["mediaFolders"])
        self.assertEqual(len(list(destination.rglob("*.png"))), 1)
        # Decode the real saved JSON through RecorderCore on Windows. This
        # also enforces Foundation's non-string dictionary representation.
        from engine.native_scene import Snapshot
        sources = [dict(id=PRIMARY, duration=2., aspect=16/9, cameraDuration=2.),
                   dict(id=package["additionalSources"][0]["id"], duration=2., aspect=9/16)]
        scene = Snapshot(dict(project=package, sources=sources, framesPerSecond=60,
                              duration=doc["duration"]), (None, None))
        self.assertTrue(scene.frame(.1, 320, 180, 16/9))
        reopened, _, warnings = load(destination)
        self.assertFalse(warnings)
        self.assertEqual(reopened["asset_info"][str((destination / image).resolve())], metadata)
        local = map_files(reopened, lambda path: Path(path).relative_to(destination.resolve()).as_posix())
        self.assertEqual(build_mac(local)["timeline"]["mediaAssets"], timeline["mediaAssets"])

        # Ignore references to absent items or dissolved folders without
        # changing valid order or leaking nonexistent members into a new save.
        locations.extend([uid(), empty, PRIMARY, uid()])
        reloaded, _ = load_mac(self.root, native)
        self.assertEqual(reloaded["asset_folders"], [
            dict(entry, assets=[str((self.root / x).resolve()) for x in entry["assets"]])
            for entry in local["asset_folders"]])

    def test_fractional_asset_import_is_canonical_in_timeline_but_preserved_in_metadata(self):
        doc=self.graph()
        image=doc["assets"][2]
        source="2024-03-26T01:08:00.352119+08:00"
        doc["asset_info"]={image:dict(id=uid(),name="test",kind="image",importedAt=source)}
        timeline=build_mac(doc)["timeline"]
        wire=next(e for e in timeline["mediaAssets"] if e["path"]==image)
        self.assertEqual(wire["importedAt"],"2024-03-25T17:08:00Z")
        self.assertEqual(doc["asset_info"][image]["importedAt"],source)
        from engine.native_transfer import edit
        actual=edit(timeline,[],"baseline")
        self.assertEqual(actual["mediaAssets"],timeline["mediaAssets"])

    def test_linked_inputs_never_serialized_or_written_outside_archive(self):
        archive = self.root / "linked-still"
        archive.mkdir()
        media = self.root / "media/screen-0001.mp4"
        stamp = media.stat().st_mtime_ns
        key = "linked/" + "b"*32 + ".mp4"
        clip = new_clip(key, 1., speed=0.)
        video = new_clip(key, 1.)
        mask = dict(type="blur", start=1., duration=.5, x=.62, y=.41)
        doc = new_project("引用", [clip, video], 320, 180, effects=[mask])
        graph = build_mac(doc, folder=archive, linked={key: media})
        self.assertEqual(graph["media"]["screen"]["relativePath"], key)
        self.assertNotIn(str(media).replace("\\", "\\\\"), json.dumps(graph))
        freeze = archive / graph["timeline"]["sourceSequence"]["segments"][0]["media"]["path"]
        with av.open(str(freeze)) as movie:
            frame = next(movie.decode(video=0))
            self.assertGreater(frame.to_ndarray(format="gray").std(), 15)
        self.assertEqual(stamp, media.stat().st_mtime_ns)
        with self.assertRaises(ValueError):
            build_mac(doc, folder=archive, linked={"../outside.mp4": media})
        with self.assertRaises(ValueError):
            build_mac(doc, folder=archive, linked={key: Path("relative.mp4")})

    def test_lens_and_speech_native_fields(self):
        doc = self.graph()
        curve = dict(x1=.15, y1=.45, x2=.68, y2=.9)
        common = dict(transition=.25, exit_transition=.25, easing="custom", custom_curve=curve,
                      enter_progress=.22, exit_progress=.15, group_id=uid())
        doc["style"].update(screen_spring_mass=1.2, screen_spring_stiffness=345., screen_spring_damping=37.,
                            vignette=.3, focus=.45, texture="film", lens_scope="whole")
        doc["camera_motion"] = [dict(id=uid(), start=.25, duration=1., shape="fullscreen", **common)]
        doc["screen_effects"] = [dict(id=uid(), start=.3, duration=.75, texture="crt", texture_strength=.7,
                                      scanline=.4, focus=.5, focus_angle=-30)]
        doc["effects"] = [
            dict(id=uid(), type="zoom", target="video", start=.25, duration=1., scale=2., **common),
            dict(id=uid(), type="tilt", start=.25, duration=1., yaw=24., **common),
            dict(id=uid(), type="audio", path="media/microphone.wav", start=0., duration=.7, audio_kind="voiceover"),
            dict(id=uid(), type="audio", path="media/system.wav", start=1., duration=.7, kind="voiceover")]
        graph, restored = self.round_trip(doc)
        timeline = graph["timeline"]
        self.assertEqual(timeline["cameraMotionClips"][0]["target"]["layout"]["kind"], "fullscreen")
        self.assertEqual(timeline["screenEffectClips"][0]["lens"]["overrides"], 4|16)
        self.assertEqual(timeline["zoomClips"][0]["target"], "overlayVideo")
        self.assertEqual(timeline["zoomClips"][0]["customCurve"], curve)
        self.assertEqual([a["kind"] for a in timeline["audioClips"]], ["voiceover"] * 2)
        effects = restored["effects"]
        self.assertEqual([e["audio_kind"] for e in effects if e["type"] == "audio"], ["voiceover"] * 2)
        for shot in restored["camera_motion"] + [e for e in effects if e["type"] in ("zoom", "tilt")]:
            for k, v in common.items():
                self.assertEqual(shot[k], v)
        lens = restored["screen_effects"][0]
        self.assertEqual(lens["focus_angle"], -30.)
        self.assertNotIn("vignette", lens)
        self.assertEqual(restored["style"]["screen_spring_stiffness"], 345.)

    def test_native_lens_and_transition_roundtrip(self):
        doc=self.graph()
        doc["style"].update(lens_mode="continuous",lens_threshold=.34,lens_scope="shotsOnly",
            motion_blur=0.,motion_blur_strength=.78,focus=0.,focus_active=True,focus_angle_saved=77.,
            vignette_strength=.52,vignette=0.)
        doc["screen_effects"]=[dict(id=uid(),start=.55,duration=.8)]
        doc["effects"]=[dict(id=uid(),type="tilt",start=.1,duration=1.,transition=.2,exit_transition=.14,
            automatic=True,follow_reference={"x":.31,"y":.75},dynamic_tilt=True,screen_entrance="上方",yaw=8.,
            preferred_enter=.85,preferred_exit=1.25,lens=dict(lens_mode="classic",lens_threshold=.1)),
            dict(id=uid(),type="zoom",start=.1,duration=.9,transition=.32,exit_transition=.1,scale=2.,
            preferred_enter=.55,preferred_exit=.77,texture_override=True,
            lens=dict(texture="film",texture_strength=.45,scanline=.77))]
        graph,restored=self.round_trip(doc)
        for k in ("lens_mode","lens_threshold","lens_scope","motion_blur","motion_blur_strength","focus",
                  "focus_active","focus_angle_saved","vignette_strength","vignette"):
            self.assertEqual(restored["style"][k],doc["style"][k],k)
        timeline=graph["timeline"]
        self.assertEqual(timeline["screenMotionClips"][0]["lensOverride"]["overrides"],1)
        self.assertEqual(timeline["zoomClips"][0]["textureOverride"]["style"],"film")
        self.assertNotIn("lensOverride",timeline["zoomClips"][0])
        self.assertEqual(timeline["screenEffectClips"][0]["lens"]["overrides"],0)
        self.assertEqual(len(restored["screen_effects"]),1)
        for shot in doc["effects"]:
            other=next(e for e in restored["effects"] if e["type"]==shot["type"])
            for key in ("preferred_enter","preferred_exit","texture_override","follow_reference",
                        "dynamic_tilt","screen_entrance","lens"):
                self.assertEqual(shot.get(key),other.get(key),key)

    def test_disabled_and_legacy_opening_roundtrip(self):
        graph=self.graph()
        graph["style"].update(opening="none",opening_preset="headline",opening_duration=.4,
                              opening_headline="保留原始值",opening_elements=["贴图","贴图"],
                              opening_order=["摄像头","摄像头"],opening_curve="gentle",opening_stagger=.89)
        native,restored=self.round_trip(graph)
        sequence=native["openingSequence"]
        self.assertFalse(sequence["isEnabled"])
        self.assertEqual(sequence["preset"],"大字")
        self.assertEqual(sequence["elementOrder"],["摄像头","屏幕","贴图"])
        self.assertEqual(sequence["includedElements"],["贴图"])
        self.assertEqual(sequence["stagger"],.89)
        self.assertEqual(restored["style"]["opening"],"none")
        self.assertEqual(restored["style"]["opening_preset"],"headline")
        self.assertEqual(restored["style"]["opening_headline"],"保留原始值")
        graph["style"].update(opening="rise3D",opening_elements=["屏幕","摄像头","贴图"])
        native,restored=self.round_trip(graph)
        self.assertAlmostEqual(native["openingSequence"]["stagger"],.11)
        self.assertEqual(restored["style"]["opening"],"rise3D")
        self.assertEqual(restored["style"]["opening_curve"],"gentle")

    def test_swift_contract_and_multisource_round_trip(self):
        native, restored = self.round_trip(self.graph())
        self.assertEqual(native["version"], 28)
        datetime.strptime(native["createdAt"], "%Y-%m-%dT%H:%M:%SZ")
        self.assertEqual(native["exportSettings"]["frameRate"], 60)
        self.assertEqual(native["canvas"]["backgroundSource"], {"kind": "dynamicFlow", "dynamicPreset": "极光流体星云"})
        self.assertEqual(native["canvas"]["borderHex"], "#8833CC")
        self.assertNotIn("borderColor", native["canvas"])
        self.assertEqual(native["canvas"]["screenFrame"], "windowDark")
        self.assertEqual(native["openingSequence"]["preset"], "大字")
        self.assertEqual(native["media"]["pointerEvents"]["startOffset"], .02)
        self.assertEqual(native["media"]["camera"]["sourceStartTime"], .12)
        self.assertEqual(len(native["additionalSources"]), 1)
        sequence = native["timeline"]["sourceSequence"]
        self.assertEqual(sequence["kind"], "edited")
        a, b, c = sequence["segments"]
        for s in (a, b, c):
            uuid.UUID(s["id"])
            self.assertGreater(s["sourceDuration"], 0)
        self.assertNotIn("sourceID", a)
        self.assertEqual(c["sourceID"], native["additionalSources"][0]["id"])
        self.assertNotEqual(c["sourceID"], PRIMARY)
        self.assertEqual(b["sourceDuration"], 1.5)
        self.assertEqual(b["sceneStyle"]["cursor"]["assetID"], "system.crosshair")
        mix = native["timeline"]["primarySegmentAudioOverrides"]
        self.assertIsInstance(mix, list)
        self.assertEqual(mix, [a["id"], {"microphoneVolume": .45, "systemVolume": .41}])
        a, b, c = restored["clips"]
        self.assertEqual([restored[k] for k in ("width", "height", "fps")], [1920, 1080, 60])
        self.assertEqual(a["in"], .125)
        self.assertEqual(a["crop"], [.05, .15, .8, .78])
        self.assertEqual(a["style"]["system_volume"], .41)
        self.assertEqual(a["offsets"], {"microphone": .03, "camera": .12, "pointer": -.02})
        self.assertEqual(b["speed"], 2.)
        self.assertEqual(b["style"]["shadow"], .6)
        self.assertFalse(b["style"]["camera_mirror"])
        self.assertTrue(restored["style"]["camera_mirror"])
        self.assertEqual(restored["style"]["camera_beauty"], .34)
        self.assertEqual(restored["style"]["camera_whitening"], .12)
        self.assertEqual(restored["style"]["pattern"], "auroraFluid")
        self.assertEqual(c["start"], 1.75)
        self.assertEqual([x["text"] for x in restored["markers"]], ["开始", "镜头"])
        self.assertAlmostEqual(restored["markers"][1]["start"], 2.12)
        self.assertEqual(len(restored["assets"]), 4)

    def test_v23_to_v28_full_recording_and_uuid_audio(self):
        for version in range(23, 29):
            with self.subTest(version=version):
                data = dict(version=version, timeline={"sourceSequence": {"kind": "fullRecording"},
                            "primarySegmentAudioOverrides": [FULL_SEGMENT, {"isMicrophoneMuted": True}]},
                            canvas={"aspectRatio": "9:16", "backgroundSource": {
                                "kind": "pattern", "patternPreset": "暗夜星阵"}},
                            exportSettings={"resolution": "1080p", "frameRate": 30})
                doc, warnings = load_mac(self.root, data)
                self.assertEqual(warnings, [])
                self.assertEqual((doc["width"], doc["height"]), (1080, 1920))
                self.assertEqual(doc["style"]["pattern"], "midnightDots")
                self.assertEqual(doc["duration"], 2.)
                self.assertTrue(doc["clips"][0]["style"]["mic_muted"])
                self.assertEqual(doc["clips"][0]["id"], FULL_SEGMENT)
                self.assertTrue(Path(doc["clips"][0]["pointer"]).is_file())

    def test_split_source_occurrences_override_crop_not_compounded(self):
        doc = self.graph()
        graph = build_mac(doc)
        graph["canvas"]["crop"] = dict(x=.1, y=.2, width=.4, height=.5)
        graph["recordingMarkers"] = [dict(id=uid(), sourceTime=.4, number=1, name="标记")]
        restored, _ = load_mac(self.root, graph)
        self.assertEqual(restored["clips"][0]["crop"], doc["clips"][0]["crop"])
        self.assertEqual(restored["clips"][1]["crop"], [.1, .2, .4, .5])
        self.assertEqual(restored["clips"][2]["crop"], [0., 0., 1., 1.])
        self.assertEqual(len(restored["markers"]), 2)
        self.assertAlmostEqual(restored["markers"][0]["start"], .275)
        self.assertAlmostEqual(restored["markers"][1]["start"], 1.1)
        self.assertNotEqual(restored["markers"][0]["id"], restored["markers"][1]["id"])

    def test_held_frames_blanks_stills_reuse_and_real_decode(self):
        c = new_clip("media/screen-0001.mp4", 2., speed=0.)
        c["in"] = .75
        hold2 = c | {"id": uid(), "duration": .5}
        doc = new_project("时钟", [c, hold2, new_clip("", 1.), new_clip("media/贴图.png", 1., speed=0.)],
                        320, 180, 30, style={"padding": 0, "shadow": 0, "background": "solid", "color": "#123456"})
        doc["markers"] = [dict(id=uid(), start=2.25, text="定格标记")]
        staged = []
        graph = build_mac(doc, folder=self.root, staged=staged)
        self.assertGreaterEqual(len(staged), 4)
        self.assertTrue(all(p.is_relative_to(self.root) for p in staged))
        stamps = {p: p.stat().st_mtime_ns for p in staged}
        again = []
        g2 = build_mac(doc, folder=self.root, staged=again)
        self.assertFalse(again)
        self.assertEqual(stamps, {p: p.stat().st_mtime_ns for p in staged})
        self.assertEqual(graph["timeline"], g2["timeline"])
        segments = graph["timeline"]["sourceSequence"]["segments"]
        self.assertEqual(segments[0]["media"]["path"], segments[1]["media"]["path"])
        self.assertEqual([s["media"]["stillRole"] for s in segments], ["freeze", "freeze", "overlayTail", "freeze"])
        for s in segments:
            with av.open(str(self.root / s["media"]["path"])) as container:
                stream = container.streams.video[0]
                self.assertAlmostEqual(float(stream.duration * stream.time_base), 1.)
                self.assertEqual(len(list(container.decode(stream))), 1)
        restored, warnings = load_mac(self.root, graph)
        self.assertEqual(warnings, [])
        self.assertEqual(restored["assets"], [])
        self.assertEqual(restored["recordings"], [])
        self.assertEqual(len(restored["clips"]), 4)
        self.assertEqual(restored["markers"][0]["start"], 2.25)
        with Renderer(restored) as renderer:
            a = renderer.render(0., 320, 180)
            self.assertTrue(np.array_equal(a, renderer.render(2.2, 320, 180)))
            self.assertGreater(a.mean(), 10.)
            self.assertEqual(renderer.render(2.8, 320, 180).max(), 0)
        doc["clips"][1]["in"] = 1.25
        build_mac(doc, folder=self.root, staged=again)
        self.assertEqual(len(again), 1)

    def test_effects_required_swift_fields_and_transition_ranges(self):
        doc = self.graph()
        def fx(kind, start=0., duration=1., **opts):
            return dict(id=uid(), type=kind, start=start, duration=duration, **opts)
        doc["effects"] = [
            fx("zoom", 0., .75, scale=1.8, x=.26, y=.76, transition=.15, exit_transition=0, pace="push"),
            fx("zoom", .75, .9, scale=2.5, transition=.15, exit_transition=.25),
            fx("zoom", 1.65, 1., scale=2.5, transition=0, exit_transition=.35, pace="pull"),
            fx("tilt", .1, .9, pitch=-12, yaw=18, roll=5, perspective=.7, transition=.15),
            fx("subtitle", text="测试字幕", second="Text", second_visible=False, box=.42, size=38.,
               color="#CCDDEE", font="Microsoft YaHei", animation="typewriter", y=.81),
            fx("text", .15, 1.7, text="测试标题", color="#881122", x=.2, y=.74, w=.23),
            fx("image", path="media/贴图.png", rotation=10., opacity=.6, x=.7, y=.23, w=.3, h=.27, radius=8),
            fx("video", path="media/人物.mp4", w=.25, h=.57, shape="rounded", radius=12., volume=.5,
               focus_x=.65, content_scale=1.2, speed=1.2, camera_mode="behind"),
            fx("spotlight", .7, 1., space="source", x=.55, y=.33, w=.4, h=.36, opacity=.54, fade_in=.08),
            fx("audio", path="media/system.wav", speed=1.3, volume=.35, fade_in=.1, fade_out=.2)]
        g, restored = self.round_trip(doc)
        tl = g["timeline"]
        self.assertEqual(tl["zoomClips"][0]["paceMode"], "缓缓推进")
        self.assertAlmostEqual(tl["zoomClips"][1]["endTime"], 1.4)
        self.assertAlmostEqual(tl["zoomClips"][2]["endTime"], 2.65)
        required = set("id timing relativePath position width rotationDegrees opacity cornerRadius borderWidth "
                       "borderColor shadowOpacity shadowRadius shadowOffsetX shadowOffsetY animation enterDuration "
                       "exitDuration backdropBlur layerIndex".split())
        for sticker in tl["stickerClips"]:
            self.assertFalse(required - sticker.keys())
            self.assertTrue((self.root / sticker["relativePath"]).is_file())
        self.assertTrue(tl["stickerClips"][0]["relativePath"].startswith("assets/title-"))
        self.assertEqual(tl["videoClips"][0]["maskShape"], "圆角矩形")
        self.assertEqual(tl["videoClips"][0]["cameraMode"], "videoInFront")
        self.assertAlmostEqual(tl["videoClips"][0]["aspect"], .57*1080/(.25*1920))
        self.assertEqual(tl["subtitleCues"][0]["secondaryText"], "Text")
        effects = {e["type"]: e for e in restored["effects"]}
        self.assertEqual(effects["text"]["text"], "测试标题")
        self.assertEqual(effects["image"]["rotation"], 10.)
        self.assertAlmostEqual(effects["spotlight"]["x"], .55)
        self.assertEqual(effects["spotlight"]["opacity"], .54)
        self.assertEqual(effects["audio"]["fade_out"], .2)
        self.assertEqual(effects["subtitle"]["animation"], "typewriter")
        self.assertFalse(effects["subtitle"]["second_visible"])
        self.assertAlmostEqual(effects["video"]["h"], .57)
        self.assertEqual(effects["video"]["camera_mode"], "behind")
        self.assertEqual(effects["tilt"]["yaw"], 18.)
        self.assertEqual(len(restored["effects"]), len(doc["effects"]))
        with Renderer(restored) as renderer:
            frame = renderer.render(.8, 640, 360)
            self.assertGreater(frame.std(), 4.)

    def test_native_system_sound_playback_and_negative_offset(self):
        clip = new_clip("media/screen-0001.mp4", .8, speed=2., system_audio="media/system.wav",
                        offsets={"system_audio": -.4}, volume=.75)
        clip["in"] = .1
        doc = new_project("声音", [clip], 320, 180, 30)
        g, restored = self.round_trip(doc)
        system = g["timeline"]["audioClips"][0]
        self.assertEqual(system["kind"], "effect")
        self.assertFalse(system["ducksUnderSpeech"])
        self.assertAlmostEqual(system["timing"]["startTime"], .15)
        self.assertAlmostEqual(system["timing"]["duration"], .65)
        self.assertAlmostEqual(system["volume"], .75 * .82)
        self.assertEqual(system["playbackRate"], 2.)
        self.assertTrue(restored["clips"][0]["style"]["system_muted"])
        path = self.root / "mixed.wav"
        build_audio(restored, path)
        audio = wav(path)
        self.assertEqual(len(audio), 38400)
        self.assertEqual(np.max(np.abs(audio[:7000])), 0)
        self.assertAlmostEqual(pitch(audio[10000:]), 428., delta=5.)

    def test_video_audio_attachment_shapes_and_clip_soundtrack(self):
        group = uid()
        clip = self.primary()
        part = dict(id=uid(), type="audio", path="media/microphone.wav", start=.22, duration=.6,
                    speed=.81, volume=.45, muted=False, microphone=True, fade_in=.1, fade_out=.05)
        part["in"] = .08
        clip.update(audio_parts=[part])
        overlay = dict(id=uid(), type="video", start=.0, duration=.56, path="media/人物.mp4",
                       audio_group=group, audio_parts=[])
        origin = dict(group=group, videoTimeAtAudioZero=-.13, videoSecondsPerAudioSecond=1.04,
                      videoRateAtDetach=1.25, microphone=False, normalizesAsVoice=False, isRecordingSound=False)
        released = dict(id=uid(), type="audio", path="media/system.wav", start=.2, duration=.48,
                        audio_kind="effect", video_origin=origin)
        page = self.root / "media/motion.html"
        page.write_text("<p>test</p>", encoding="utf8")
        motion = dict(id=uid(), type="motion", start=.4, duration=.6, path="media/人物.mp4",
                      html_path="media/motion.html", soundtrack=dict(path="media/system.wav", volume=.57,
                                                                    fade_in=.2, fade_out=.08))
        doc = new_project("测试", [clip], 320, 180, effects=[overlay, released, motion])
        graph, rebuilt = self.round_trip(doc)
        timeline = graph["timeline"]
        native = timeline["primarySegmentAudioOverrides"][1]["videoAudio"]["linked"]["_0"][0]
        self.assertTrue(native["videoOrigin"]["microphone"])
        self.assertEqual(timeline["videoClips"][0]["videoAudio"], {"detached": {"_0": group}})
        self.assertEqual(timeline["animationClips"][0]["soundtrack"]["volume"], .57)
        self.assertEqual(timeline["audioClips"][0]["videoOrigin"], origin)
        item = rebuilt["clips"][0]["audio_parts"][0]
        for field in ("id", "start", "duration", "speed", "volume", "microphone", "in", "fade_in", "fade_out"):
            self.assertEqual(item[field], part[field])
        effects = {e["type"]: e for e in rebuilt["effects"]}
        self.assertEqual(effects["video"]["audio_group"], group)
        self.assertEqual(effects["video"]["audio_parts"], [])
        self.assertEqual(effects["audio"]["video_origin"], origin)
        self.assertEqual(Path(effects["motion"]["soundtrack"]["path"]), self.root / "media/system.wav")
        self.assertEqual(effects["motion"]["soundtrack"]["fade_out"], .08)

    def test_reject_outside_package_and_wrong_schema(self):
        good = build_mac(self.graph())
        for version in (22, 29, "28"):
            with self.assertRaises(ValueError):
                load_mac(self.root, good | {"version": version})
        for relative in ("../../out.mp4", "/tmp/out.mp4", r"C:\out.mp4", r"\\server\share\file",
                         "file:///etc/sample.mp4", "media/screen.mp4:ads", "media/CON.mov", "media/.. /abc"):
            bad = copy.deepcopy(good)
            bad["media"]["screen"]["relativePath"] = relative
            with self.assertRaises(ValueError):
                load_mac(self.root, bad)
            with self.assertRaises(ValueError):
                build_mac(new_project("bad", [new_clip(relative, 1.)], 320, 180))
        bad = copy.deepcopy(good)
        bad["additionalSources"][0]["id"] = PRIMARY
        with self.assertRaises(ValueError):
            load_mac(self.root, bad)
        bad = copy.deepcopy(good)
        bad["media"]["microphone"]["relativePath"] = "media/absent.wav"
        doc, warn = load_mac(self.root, bad)
        self.assertTrue(warn)
        self.assertNotIn("microphone", doc["clips"][0])
        bad["media"]["screen"]["relativePath"] = "media/absent.mp4"
        with self.assertRaises(FileNotFoundError):
            load_mac(self.root, bad)

    def test_editable_primary_html_and_marker_clock_after_split(self):
        page = self.root / "media" / "primary.dmhtml"
        page.write_text("<html><body>DogSC</body></html>", encoding="utf8")
        clock_id = uid()
        visual = new_clip("media/screen-0001.mp4", .75, inserted_id=clock_id, source_duration=3.237,
                          html_path="media/primary.dmhtml", uses_frame_style=True,
                          properties={"caption": "测试", "weight": .7},
                          elementEdits={"label": {"text": "可编辑"}},
                          soundtrack={"path": "media/system.wav", "volume": .4},
                          cameraSlot=dict(x=.2, y=.1, width=.6, height=.4, aspect=1.5, radius=.15,
                                          aboveGraphics=True))
        later = visual | {"id": uid(), "in": .75, "speed": 2., "duration": .5}
        doc = new_project("动效", [self.primary(), visual, later], 320, 180, 30,
                          assets=["media/primary.dmhtml"])
        doc["markers"] = [dict(id=uid(), start=1.9, duration=.25, number=15, text="切口后")]
        native, restored = self.round_trip(doc)
        _, a, b = native["timeline"]["sourceSequence"]["segments"]
        self.assertEqual(a["media"]["path"], b["media"]["path"])
        self.assertEqual(a["media"]["motionPath"], "media/primary.dmhtml")
        self.assertEqual(a["media"]["soundPath"], "media/system.wav")
        self.assertEqual(native["timeline"]["mediaAssets"][0]["kind"], "animation")
        with av.open(str(self.root / a["media"]["path"])) as movie:
            stream = movie.streams.video[0]
            self.assertAlmostEqual(float(stream.duration * stream.time_base), 3.337, delta=.0011)
            self.assertEqual(len(list(movie.decode(stream))), 1)
        self.assertEqual(native["recordingMarkers"][0]["insertedSourceID"], uuid_for(clock_id))
        self.assertAlmostEqual(restored["markers"][0]["start"], 1.9)
        self.assertEqual(native["recordingMarkers"][0]["duration"], .25)
        self.assertEqual(restored["markers"][0]["duration"], .25)
        self.assertEqual(restored["markers"][0]["number"], 15)
        self.assertTrue(restored["clips"][1]["path"].endswith("screen-0001.mp4"))
        for seg in (a, b):
            del seg["media"]["windowsPreviewPath"]
        legacy, warnings = load_mac(self.root, native)
        self.assertFalse(warnings)
        for clip in legacy["clips"][1:]:
            self.assertFalse(clip["path"])
            self.assertEqual(Path(clip["html_path"]), page)
            self.assertEqual(clip["properties"], visual["properties"])
            self.assertEqual(clip["elementEdits"], visual["elementEdits"])
            self.assertEqual(clip["cameraSlot"], visual["cameraSlot"])
            self.assertAlmostEqual(clip["source_duration"], 3.237)
            self.assertAlmostEqual(clip["soundtrack"]["volume"], .4)

    def test_font_design_and_native_title_survive_roundtrip(self):
        doc = self.graph()
        doc["effects"] = [
            dict(id=uid(), type="text", face="spaced", text="标题", color="#FF7700", w=.36,
                 start=0., duration=1., animation="slideTopLeft", animation_curve="gentle", exit_duration=.3),
            dict(id=uid(), type="subtitle", font_design="mono", start=.1, duration=.7,
                 text="主行", second="Secondary", anchor="bottom", y=.91),
        ]
        native, restored = self.round_trip(doc)
        card = native["timeline"]["stickerClips"][0]
        self.assertEqual(card["animationCurve"], "gentle")
        self.assertEqual(card["exitAnimation"], "slideBottomRight")
        title = next(e for e in restored["effects"] if e["type"] == "text")
        self.assertEqual(title["card_original"], ["标题", "spaced", "#FF7700"])
        self.assertEqual(Path(title["path"]), self.root / card["relativePath"])
        cue = next(e for e in restored["effects"] if e["type"] == "subtitle")
        self.assertEqual(cue["font_design"], "mono")
        self.assertEqual(cue["anchor"], "bottom")
        self.assertAlmostEqual(cue["y"], .91)

    def test_sticker_automatic_exit_and_inactive_mask_values_survive(self):
        doc = self.graph()
        doc["effects"] = [
            dict(id=uid(), type="image", start=i * .6, duration=.6,
                 path="media/贴图.png", animation=style, enter_duration=.4,
                 exit_duration=.3, **manual)
            for i, (style, manual) in enumerate([
                ("none", {}), ("slideTopLeft", {}), ("fade", dict(exit_animation="slideRight"))
            ])
        ] + [dict(id=uid(), type="blur", space="source", transition_style="none",
                  start=.1, duration=1., radius=22., roundness=.08, dim=.61)]
        native, restored = self.round_trip(doc)
        first, second, third = native["timeline"]["stickerClips"]
        self.assertEqual(first["animation"], "none")
        self.assertEqual((first["enterDuration"], first["exitDuration"]), (.4, .3))
        self.assertNotIn("exitAnimation", first)
        self.assertNotIn("exitAnimation", second)
        self.assertEqual(third["exitAnimation"], "slideRight")
        images = sorted((e for e in restored["effects"] if e["type"] == "image"),
                        key=lambda e: e["start"])
        self.assertNotIn("exit_animation", images[0])
        self.assertNotIn("exit_animation", images[1])
        self.assertEqual(images[2]["exit_animation"], "slideRight")
        mask = next(e for e in restored["effects"] if e["type"] == "blur")
        self.assertAlmostEqual(mask["dim"], .61)
        self.assertEqual(mask["roundness"], .08)
        self.assertEqual(mask["radius"], 22.)

    def test_generated_files_rollback_and_untrusted_html(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        folder = Path(temp.name)
        doc = new_project("cancel", [new_clip("", 1.), new_clip("missing.mov", 1., speed=0.)], 320, 180)
        with self.assertRaises(InterruptedError):
            build_mac(doc, folder=folder, cancel=lambda: True)
        self.assertFalse(list(folder.rglob("*")))
        with self.assertRaises(FileNotFoundError):
            build_mac(doc, folder=folder)
        self.assertFalse(list(folder.rglob("*.mov")))
        path = self.root / "media" / "local.html"
        path.write_text("<script>throw Error('test')</script>", encoding="utf8")
        g = build_mac(self.graph())
        camera = dict(source="camera", x=.12, y=.3, width=.4, height=.3, radius=.1,
                      aspect=16/9, aboveGraphics=True, contentPosition=dict(x=.3, y=.7), contentScale=1.4)
        g["timeline"]["animationClips"] = [dict(id=uuid_for(123), sourcePath="media/local.html",
            timing=dict(startTime=0., duration=1.), width=.8, opacity=.9, position={"x": .4, "y": .5},
            timeOffset=.3, playbackRate=.8, cameraSlot=camera,
            properties={"size": {"number": {"_0": 45.}}, "text": {"string": {"_0": "示例"}}},
            elementEdits={"photo": {"image": "media/贴图.png", "hidden": False}, "title": {"text": "标题"}})]
        restored, warnings = load_mac(self.root, g)
        self.assertEqual([], warnings)
        fx = restored["effects"][0]
        self.assertEqual(fx["type"], "motion")
        self.assertEqual(Path(fx["html_path"]), path)
        self.assertEqual(fx["path"], "")
        self.assertEqual(fx["properties"], {"size": 45., "text": "示例"})
        self.assertEqual(fx["cameraSlot"], camera)
        self.assertEqual((fx["w"], fx["h"], fx["in"], fx["speed"]), (.8, .8, .3, .8))
        self.assertTrue(fx["elementEdits"]["photo"]["image"].startswith("data:image/png;base64,"))
        self.assertEqual(fx["elementEdits"]["title"]["text"], "标题")
        doc = self.graph()
        doc["effects"] = [fx | dict(html_path="media/local.html")]
        graph, twice = self.round_trip(doc)
        animation = graph["timeline"]["animationClips"][0]
        picture = animation["elementEdits"]["photo"]["image"]
        self.assertTrue(picture.startswith("assets/motion-image-"))
        self.assertEqual((self.root / picture).read_bytes(), (self.root / "media/贴图.png").read_bytes())
        self.assertEqual(twice["effects"][0]["elementEdits"], fx["elementEdits"])
        for bad in ("../secret.png", "https://example.invalid/image.png", "media/local.html",
                    "data:image/png;base64,VGVzdA=="):
            animation["elementEdits"]["photo"]["image"] = bad
            clean, warnings = load_mac(self.root, graph)
            self.assertTrue(warnings)
            self.assertNotIn("image", clean["effects"][0]["elementEdits"]["photo"])


if __name__ == "__main__":
    unittest.main()
