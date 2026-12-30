"""Only generated library copies in a fresh temporary root may reach the Windows Shell."""

from __future__ import annotations

from copy import deepcopy
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PySide6.QtGui import QImage
from studio.asset_bin import AssetStore
from studio.library_removal import remove, owned_entry
from studio import library_recycle


def project():
    return dict(clips=[], effects=[], assets=[], style={})


class LibraryRemoval(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(prefix="DogSC-Generated-")
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.store = AssetStore(self.base / "Favorites")
        self.data = project()

    def create(self, name):
        image = QImage(72, 44, QImage.Format.Format_RGB32)
        image.fill(0xFF3687FA)
        origin = self.base / name
        self.assertTrue(image.save(str(origin), "PNG"))
        copied = Path(self.store.add([origin])[0])
        self.assertEqual(copied.parent, self.base / "Favorites" / "Media")
        self.assertEqual(copied.read_bytes(), origin.read_bytes())
        return origin, copied

    def test_undo_restores_order_folder_and_source_maps_without_rewinding_other_edits(self):
        first, a = self.create("first.png")
        second, b = self.create("second.png")
        third, c = self.create("third.png")
        with self.store.edit() as data:
            data["asset_folders"] = [dict(id="folder", name="First", assets=[str(c), str(a), str(b)])]
        with patch.object(library_recycle, "recycle", return_value=None) as move:
            op = remove(self.store, [str(b), str(c)], self.data)
            self.assertEqual(move.call_count, 2)
        self.assertFalse(op.trashed)
        self.assertTrue(all(p.exists() for p in (first, a, second, b, third, c)))
        self.assertEqual(self.store.load()["assets"], [str(a)])
        fourth, d = self.create("fourth.png")
        with self.store.edit() as data:
            data["asset_folders"][0]["name"] = "Renamed"
            data["asset_folders"][0]["assets"].append(str(d))
        op.undo(self.store)
        final = self.store.load()
        self.assertEqual(final["assets"], [str(a), str(b), str(c), str(d)])
        self.assertEqual(
            final["asset_folders"], [dict(id="folder", name="Renamed", assets=[str(c), str(a), str(b), str(d)])]
        )
        self.assertEqual(
            self.store.favorites(final, [str(p) for p in (first, second, third, fourth)]),
            {str(first): str(a), str(second): str(b), str(third): str(c), str(fourth): str(d)},
        )

    def test_legacy_changed_video_and_project_references_are_never_recycled(self):
        _, video = self.create("video.mp4")
        _, changed = self.create("changed.png")
        _, legacy = self.create("legacy.png")
        _, active = self.create("active.png")
        _, linked = self.create("linked.png")
        changed.write_bytes(b"new data")
        os.link(linked, self.base / "additional.png")
        self.data["assets"].append(str(active))
        with self.store.edit() as entries:
            entries["owned"].pop(legacy.name)
        paths = self.store.load()["assets"]
        with patch.object(library_recycle, "recycle", side_effect=AssertionError("Unowned file")):
            op = remove(self.store, paths, self.data)
            self.assertFalse(op.trashed)
            self.assertEqual(self.store.load()["assets"], [])
            self.assertTrue(all(v.is_file() for v in (video, changed, legacy, active, linked)))
            op.undo(self.store)
            self.assertEqual(self.store.load()["assets"], paths)

    def test_original_and_unverified_existing_files_are_not_claimed(self):
        origin, copy = self.create("source.png")
        tracked = self.store.load()
        self.assertTrue(owned_entry(self.store, tracked, copy))
        self.assertFalse(owned_entry(self.store, tracked, origin))
        with self.store.edit() as data:
            data.pop("owned")
        same = self.store.add([origin])[0]
        self.assertFalse(owned_entry(self.store, self.store.load(), same))
        with patch.object(library_recycle, "recycle", side_effect=AssertionError("Unowned file")):
            self.assertIsNone(remove(self.store, [origin], self.data))
            self.assertFalse(remove(self.store, [same], self.data).trashed)
        self.assertTrue(copy.exists())
        self.assertTrue(origin.exists())

    def test_retained_video_restores_the_original_copy_after_source_moves(self):
        origin, copy = self.create("recording.mp4")
        before = self.store.load()
        with patch.object(library_recycle, "recycle", side_effect=AssertionError("Video must stay linked")):
            op = remove(self.store, [copy], self.data)
            self.assertFalse(op.trashed)
            after = self.store.load()
            self.assertEqual(after["sources"], before["sources"])
            self.assertFalse(self.store.favorites(after, [str(origin), str(copy)]))
            origin.rename(self.base / "moved.mp4")
            self.assertEqual(self.store.add([origin]), [str(copy)])
            self.assertEqual(self.store.load(), before)
            remove(self.store, [copy], self.data)
            origin.write_bytes(b"different version")
            self.assertEqual(self.store.add([origin]), [str(copy)])
            self.assertNotEqual(origin.read_bytes(), copy.read_bytes())
            remove(self.store, [copy], self.data)
            copy.write_bytes(b"another file took its place")
            reimported = Path(self.store.add([origin])[0])
            self.assertNotEqual(copy, reimported)
            self.assertEqual(reimported.read_bytes(), origin.read_bytes())

    def test_unavailable_shell_leaves_original_and_copy_readable(self):
        original, file = self.create("sample.png")
        with patch.object(library_recycle, "recycle", side_effect=OSError("Unavailable")):
            op = remove(self.store, [file], self.data)
        self.assertEqual(file.read_bytes(), original.read_bytes())
        self.assertFalse(op.trashed)
        self.assertFalse(self.store.load()["assets"])
        op.undo(self.store)
        self.assertEqual(self.store.load()["assets"], [str(file)])

    def test_invalid_shell_ticket_is_never_passed_to_the_os(self):
        with patch.object(library_recycle, "_Shell", side_effect=AssertionError("Invalid identifier")):
            for ticket in (None, b"", b"\x01\0\0\0", b"\xff\xff\0\0", b"\x02\0\0\0\0", b"\x04\0xy"):
                self.assertFalse(library_recycle.restore(ticket, self.base / "missing.png", lambda: True))

    def test_malformed_ownership_rejects_catalog_without_touching_files(self):
        origin, copy = self.create("untouched.png")
        with self.store.edit() as data:
            data["owned"] = None
        before = self.store.file.read_bytes()
        with patch.object(library_recycle, "recycle", side_effect=AssertionError("Invalid ownership")):
            with self.assertRaises(ValueError):
                remove(self.store, [copy], self.data)
        self.assertEqual(self.store.file.read_bytes(), before)
        self.assertEqual(origin.read_bytes(), copy.read_bytes())

    def test_catalog_failure_compensates_only_for_its_own_shell_move(self):
        origin, file = self.create("restore.png")
        before = deepcopy(self.store.load())
        recovery = self.base / "temporary-test-bin"

        def move(path, guard):
            self.assertTrue(guard())
            self.assertEqual(path, file)
            path.rename(recovery)
            return b"isolated"

        def put_back(ticket, path, guard):
            self.assertEqual((ticket, path), (b"isolated", file))
            self.assertTrue(guard())
            recovery.rename(file)
            return True

        with (
            patch.object(library_recycle, "recycle", move),
            patch.object(library_recycle, "restore", put_back),
            patch("studio.storage.write_json", side_effect=OSError("Cannot publish")),
        ):
            with self.assertRaises(OSError):
                remove(self.store, [file], self.data)
        self.assertEqual(self.store.load(), before)
        self.assertEqual(origin.read_bytes(), file.read_bytes())

    @unittest.skipUnless(
        os.name == "nt" and os.environ.get("DOGSC_TEST_RECYCLE") == "1",
        "Opt-in isolated Windows Shell round trip",
    )
    def test_shell_managed_round_trip_and_no_overwrite(self):
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance() or QApplication(["DogSC-Generated", "-platform", "offscreen"])
        self.assertEqual(app.platformName(), "offscreen")
        origin, file = self.create("generated.png")
        original = origin.read_bytes()
        before = self.store.load()
        self.assertTrue(file.is_relative_to(self.base / "Favorites" / "Media"))
        op = remove(self.store, [file], self.data)
        self.assertEqual(list(op.trashed), [str(file)])
        self.assertFalse(file.exists())
        self.assertEqual(origin.read_bytes(), original)
        with file.open("xb") as handle:
            handle.write(b"generated collision")
        with self.assertRaises(FileExistsError):
            op.undo(self.store)
        self.assertEqual(file.read_bytes(), b"generated collision")
        self.assertFalse(self.store.load()["assets"])
        file.unlink()
        op.undo(self.store)
        self.assertEqual(file.read_bytes(), original)
        self.assertEqual(self.store.load(), before)


if __name__ == "__main__":
    unittest.main()
