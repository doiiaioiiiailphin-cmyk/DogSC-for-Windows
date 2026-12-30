"""Local-only recording recovery. All media, devices and paths are fixtures."""
from __future__ import annotations

from contextlib import ExitStack
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import UUID

import av
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from capture import CaptureConfig, CaptureError, CaptureResult, Device, Recorder, recover_recording
from capture import recording
from recorder.ownership import TakeOwnership


class TakeIdentity(unittest.TestCase):
    """All filesystem changes are inside an isolated synthetic recording."""
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.folder = self.root / "Sample.dogscproject"
        self.folder.mkdir()
        self.ticket = TakeOwnership.reserve(self.folder)
        self.clip = self.folder / "media" / "screen.mp4"
        self.clip.parent.mkdir()
        self.clip.write_bytes(b"recording fixture")
        self.owner = self.ticket.seal(self.clip)

    def test_current_recording_binds_package_media_volume_and_file(self):
        self.assertTrue(self.owner.eligible(self.folder, self.clip))
        self.assertEqual(len({v[0] for v in (self.owner.package,self.owner.media,self.owner.video)}), 1)
        self.assertEqual(len({v[1] for v in (self.owner.package,self.owner.media,self.owner.video)}), 3)
        self.assertIs(self.owner.seal(self.clip), self.owner)
        self.assertFalse(self.owner.eligible(self.folder, self.clip.with_name("camera.mp4")))
        with patch("recorder.ownership._identity",return_value=(0,0,0)):
            self.assertFalse(self.owner.eligible(self.folder, self.clip))

    def test_package_replaced_before_finalization_never_acquires_discard_rights(self):
        original = self.root / "Original.dogscproject"
        self.assertEqual(self.folder.parent, self.root)
        self.folder.rename(original)
        self.clip.parent.mkdir(parents=True)
        self.clip.write_bytes(b"replacement fixture")
        late = self.ticket.seal(self.clip)
        self.assertFalse(late.eligible(self.folder, self.clip))
        self.assertFalse(late.matches(self.folder, self.clip))
        self.assertEqual((original/"media/screen.mp4").read_bytes(), b"recording fixture")

    def test_replaced_media_directory_cannot_inherit_original_video(self):
        old = self.folder / "media-old"
        self.assertEqual(self.clip.resolve().parents[2], self.root)
        self.clip.parent.rename(old)
        self.clip.parent.mkdir()
        (old/self.clip.name).rename(self.clip)
        self.assertFalse(self.owner.eligible(self.folder, self.clip))
        self.assertEqual(self.clip.read_bytes(), b"recording fixture")

    def test_metadata_failure_never_rebinds_even_when_access_returns(self):
        with patch("recorder.ownership._identity",side_effect=PermissionError):
            self.assertFalse(self.owner.eligible(self.folder, self.clip))
            self.assertIsNone(self.owner.matches(self.folder, self.clip))
            unavailable = TakeOwnership.reserve(self.folder).seal(self.clip)
        self.assertFalse(unavailable.eligible(self.folder, self.clip))
        self.assertTrue(self.owner.eligible(self.folder, self.clip))

    def test_manifest_existence_or_metadata_error_blocks_recycling_only(self):
        with patch.object(Path, "lstat", side_effect=PermissionError):
            self.assertFalse(self.owner.eligible(self.folder, self.clip))
        (self.folder/"project.json").write_bytes(b"{}")
        self.assertFalse(self.owner.eligible(self.folder, self.clip))
        self.assertTrue(self.owner.matches(self.folder, self.clip))

    def test_optional_tracks_only_bind_named_files_and_reject_replacement(self):
        media = self.folder / "media"
        result = CaptureResult(self.clip, 2., 320, 180, 30,
            camera=media/"camera-0001.mov", system_audio=media/"system.m4a",
            microphone=media/"microphone.m4a", pointer=self.folder/"events/pointer.jsonl")
        names = ("camera","system_audio","microphone","pointer")
        with patch.object(Path,"iterdir",side_effect=AssertionError("No directory enumeration")):
            for name in names:
                path = getattr(result,name)
                path.parent.mkdir(exist_ok=True)
                path.write_bytes(name.encode())
            ticket = self.ticket.seal_result(result)
            self.assertTrue(ticket.eligible(self.folder, self.clip))
            for name in names:
                with self.subTest(track=name):
                    path = getattr(result,name)
                    self.assertEqual(path.resolve().parents[2], self.root)
                    old = path.with_suffix(".original")
                    path.rename(old)
                    self.assertFalse(ticket.eligible(self.folder, self.clip))
                    path.write_bytes(b"unrelated fixture")
                    self.assertFalse(ticket.eligible(self.folder, self.clip))
                    filtered = ticket.available_result(result)
                    self.assertEqual(filtered.screen,self.clip)
                    self.assertIsNone(getattr(filtered,name))
                    self.assertEqual(getattr(result,name),path)
                    self.assertTrue(all(getattr(filtered, other) for other in names if other != name))
                    path.rename(path.with_suffix(".unrelated"))
                    old.rename(path)
                    self.assertIs(ticket.available_result(result),result)
                    self.assertTrue(ticket.eligible(self.folder, self.clip))

    def test_optional_track_outside_package_is_never_probed(self):
        out = self.root/"other.mov"
        result = CaptureResult(self.clip, 2., 320, 180, 30, camera=out)
        from recorder import ownership
        with patch.object(ownership,"_read",wraps=ownership._read) as read:
            bound = self.ticket.seal_result(result)
            self.assertFalse(bound.eligible(self.folder, self.clip))
            self.assertIsNone(bound.available_result(result).camera)
            self.assertNotIn(out,[item.args[0] for item in read.call_args_list])


class Recovery(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory())).resolve()
        self.folder = self.root / "Example.dogscproject"
        self.manifest = self.folder / "recovery" / "manifest.json"
        desktop = Device("21","TestSurface",(0,0,320,180),pid=11)
        stack.enter_context(patch.object(recording,"resolve_desktop",
                                         return_value=(desktop,(0,0,0,0))))
        stack.enter_context(patch.object(recording,"device_audio",return_value=("USB","mic")))
        for name in ("VideoInput","AudioInput"):
            stack.enter_context(patch.object(recording,name,side_effect=AssertionError(name)))
        stack.enter_context(patch.object(Recorder,"_launch",side_effect=AssertionError("worker")))

    def reserve(self):
        rec = Recorder(CaptureConfig(self.folder,mode="window",target_id="21",
                                        camera="test",microphone="mic",system_audio=True))
        rec._reserve()
        return rec

    def media(self):
        rec = self.reserve()
        files = rec._paths
        with av.open(str(files["screen"]),"w") as out:
            stream=out.add_stream("mpeg4",rate=30)
            stream.width,stream.height,stream.pix_fmt=320,180,"yuv420p"
            for i in range(3):
                a=np.full((180,320,3),i*24,dtype=np.uint8)
                frame=av.VideoFrame.from_ndarray(a,format="rgb24")
                frame.pts=i
                for packet in stream.encode(frame):
                    out.mux(packet)
            for packet in stream.encode():
                out.mux(packet)
        shutil.copyfile(files["screen"],files["camera"])
        with av.open(str(files["microphone"]),"w") as out:
            stream=out.add_stream("aac",rate=48000)
            stream.layout="mono"
            frame=av.AudioFrame.from_ndarray(np.zeros((1,4800),np.float32),format="fltp",layout="mono")
            frame.sample_rate=48000
            for packet in stream.encode(frame):
                out.mux(packet)
            for packet in stream.encode():
                out.mux(packet)
        shutil.copyfile(files["microphone"],files["system_audio"])
        files["pointer"].write_text('{"time":0.0}\n',encoding="utf-8")
        return rec,json.loads(self.manifest.read_text("utf-8"))

    def write(self, data):
        self.manifest.write_text(json.dumps(data),encoding="utf-8")

    def test_initial_manifest_and_all_updates_have_identical_sources(self):
        cases = [
            (dict(mode="window",target_id="21",cursor=False),set()),
            (dict(mode="region",region=(8,12,160,90),cursor=False,keyboard=True),{"pointer"}),
            (dict(mode="display",system_audio=True,camera="x",microphone="mic"),
             {"system_audio","microphone","camera","pointer"}),
            (dict(mode="camera",target_id="solo",camera="solo",microphone="mic"),{"microphone"}),
            (dict(mode="device",target_id="usb",system_audio=True,microphone="mic",camera="x"),
             {"system_audio","microphone","camera"}),
        ]
        for index,(kwargs,extra) in enumerate(cases):
            with self.subTest(source=kwargs["mode"]):
                folder=self.root / ("Sample"+str(index)+".dogscproject")
                recorder=Recorder(CaptureConfig(folder,**kwargs))
                recorder._reserve()
                first=json.loads(recorder._manifest.read_text("utf-8"))
                self.assertEqual(first["state"],"starting")
                self.assertEqual(set(first["tracks"]),extra|{"screen"})
                self.assertEqual(first["screenFile"],first["tracks"]["screen"])
                for state in ("recording","paused","failed","complete"):
                    recorder._journal(state)
                    current=json.loads(recorder._manifest.read_text("utf-8"))
                    self.assertEqual(current["tracks"],first["tracks"])
                    self.assertEqual(current["state"],state)
                self.assertEqual(list(recorder._manifest.parent.glob("*.tmp")),[])

    def test_only_explicitly_named_tracks_recover_from_current_manifests(self):
        recorder,doc=self.media()
        media=recorder._paths
        original={role:file.read_bytes() for role,file in media.items()}
        for listing in ({},{"screen":doc["screenFile"]}):
            with self.subTest(listing=listing):
                self.write(dict(doc,state="complete",tracks=listing))
                restored=recover_recording(self.folder)
                self.assertEqual(restored.screen,media["screen"])
                self.assertFalse(restored.warnings)
                for role in ("microphone","system_audio","pointer","camera"):
                    self.assertIsNone(getattr(restored,role))
        self.write(dict(doc,tracks={"camera":doc["tracks"]["camera"]}))
        restored=recover_recording(self.folder)
        self.assertEqual(restored.camera,media["camera"])
        self.assertIsNone(restored.pointer)
        self.assertIsNone(restored.system_audio)
        self.assertIsNone(restored.microphone)
        del doc["tracks"]
        self.write(doc)
        old=recover_recording(self.folder)
        for role,file in media.items():
            self.assertEqual(getattr(old,role),file)
            self.assertEqual(file.read_bytes(),original[role])

    def test_damaged_optional_metadata_keeps_declared_playable_media(self):
        recorder,doc=self.media()
        inventory=doc["tracks"].copy()
        inventory.update(microphone=["invalid"],pointer="../denied.jsonl")
        self.write(dict(doc,tracks=inventory,state="failed",targetFrameRate="broken"))
        restored=recover_recording(self.folder)
        self.assertEqual(restored.screen,recorder._paths["screen"])
        self.assertEqual(restored.fps,30)
        self.assertEqual(restored.camera,recorder._paths["camera"])
        self.assertEqual(restored.system_audio,recorder._paths["system_audio"])
        self.assertIsNone(restored.microphone)
        self.assertIsNone(restored.pointer)
        self.assertTrue(restored.warnings)
        for malformed in (None,[],"invalid",12):
            self.write(dict(doc,state="complete",tracks=malformed))
            restored=recover_recording(self.folder)
            self.assertEqual(restored.screen,recorder._paths["screen"])
            self.assertIsNone(restored.camera)
            self.assertIsNone(restored.microphone)
            self.assertIsNone(restored.system_audio)
            self.assertIsNone(restored.pointer)
            self.assertTrue(restored.warnings)

    def test_unreadable_manifest_is_read_only(self):
        rec,doc=self.media()
        original={p:p.read_bytes() for p in rec._paths.values()}
        for bad in ("","{","null","[]","{}",'{"tracks":null}'):
            self.manifest.write_text(bad,encoding="utf-8")
            with self.assertRaises(CaptureError):
                recover_recording(self.folder)
            self.assertEqual(self.manifest.read_text("utf-8"),bad)
        self.manifest.unlink()
        with self.assertRaises(CaptureError):
            recover_recording(self.folder)
        self.assertFalse(self.manifest.exists())
        for file,payload in original.items():
            self.assertEqual(file.read_bytes(),payload)

    def test_failed_manifest_write_removes_only_its_own_scratch_file(self):
        rec=self.reserve()
        original=self.manifest.read_bytes()
        taken=UUID(int=123)
        unrelated=self.manifest.with_name("."+taken.hex+".tmp")
        unrelated.write_text("keep",encoding="utf-8")
        with patch.object(recording,"uuid4",return_value=taken):
            rec._journal("recording")
        with patch.object(recording.os,"replace",side_effect=PermissionError("busy")):
            for _ in range(4):
                rec._journal("paused")
        with patch.object(recording.os,"fsync",side_effect=OSError("full")):
            rec._journal("failed")
        self.assertEqual(self.manifest.read_bytes(),original)
        self.assertEqual(list(self.manifest.parent.glob("*.tmp")),[unrelated])
        self.assertEqual(unrelated.read_text("utf-8"),"keep")
        self.assertEqual(len(rec.warnings),1)
        rec._journal("complete")
        self.assertEqual(json.loads(self.manifest.read_text("utf-8"))["state"],"complete")

    def test_displaced_scratch_path_is_not_removed(self):
        rec=self.reserve()
        original=self.manifest.read_bytes()
        displaced=self.folder/"recovery"/"saved.json"
        def change_owner(tmp, target):
            self.assertEqual(target,self.manifest)
            tmp.rename(displaced)
            tmp.write_text("different file",encoding="utf-8")
            raise PermissionError("moved")
        with patch.object(recording.os,"replace",side_effect=change_owner):
            rec._journal("recording")
        other, = self.manifest.parent.glob("*.tmp")
        self.assertEqual(other.read_text("utf-8"),"different file")
        self.assertEqual(self.manifest.read_bytes(),original)
        self.assertEqual(json.loads(displaced.read_text("utf-8"))["state"],"recording")


if __name__=="__main__":
    unittest.main()
